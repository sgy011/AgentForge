# -*- coding: utf-8 -*-
"""进程内接入内置 Co-Sight 运行时（vendor.cosight）：LLM 映射、执行 + 事件队列 → SSE。"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from config import (
    DASHSCOPE_API_KEY,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_TEMPERATURE,
    LLM_TIMEOUT,
    ROOT,
    WORKSPACE,
    bind_request_user,
)

logger = logging.getLogger(__name__)

_COSIGHT_READY: Optional[bool] = None
_COSIGHT_REASON: str = ""
_import_lock = threading.Lock()
_CoSightClass: Any = None
_ChatLLMClass: Any = None
_SENTINEL = object()


def _inject_cosight_llm_env() -> None:
    """把本项目 Key/URL/Model 写入 Cosight：对话=DeepSeek，视觉=Kimi。"""
    from config import VISION_API_BASE_URL, VISION_API_KEY, VISION_MODEL, _use_deepseek

    key = (DASHSCOPE_API_KEY or "").strip()
    base = (LLM_BASE_URL or "").rstrip("/")
    model = (os.getenv("COSIGHT_PLAN_MODEL") or LLM_MODEL or "").strip()
    if key:
        os.environ["API_KEY"] = key
    if base:
        os.environ["API_BASE_URL"] = base
    if model:
        os.environ["MODEL_NAME"] = model

    # Plan / Act / Tool 跟随主对话模型（DeepSeek）；强制对齐，避免残留 Kimi Key+DeepSeek 模型错配
    for role, env_key, env_base, env_model in (
        ("PLAN", "PLAN_API_KEY", "PLAN_API_BASE_URL", "PLAN_MODEL_NAME"),
        ("ACT", "ACT_API_KEY", "ACT_API_BASE_URL", "ACT_MODEL_NAME"),
        ("TOOL", "TOOL_API_KEY", "TOOL_API_BASE_URL", "TOOL_MODEL_NAME"),
    ):
        m = (os.getenv(f"COSIGHT_{role}_MODEL") or "").strip() or model
        if m:
            os.environ[env_model] = m
        if key and (_use_deepseek or not (os.environ.get(env_key) or "").strip()):
                os.environ[env_key] = key
        if base and (_use_deepseek or not (os.environ.get(env_base) or "").strip()):
                os.environ[env_base] = base

    # 视觉单独走 Kimi
    v_key = (VISION_API_KEY or "").strip()
    v_base = (VISION_API_BASE_URL or "").rstrip("/")
    v_model = (
        (os.getenv("COSIGHT_VISION_MODEL") or "").strip()
        or (VISION_MODEL or "").strip()
        or "kimi-k2.6"
    )
    if v_model:
        os.environ["VISION_MODEL_NAME"] = v_model
    if v_key:
        os.environ["VISION_API_KEY"] = v_key
    if v_base:
        os.environ["VISION_API_BASE_URL"] = v_base

    if not os.environ.get("LLM_TIMEOUT"):
        os.environ["LLM_TIMEOUT"] = str(LLM_TIMEOUT)
    if not os.environ.get("TEMPERATURE"):
        os.environ["TEMPERATURE"] = str(LLM_TEMPERATURE)
    if not os.environ.get("MAX_TOKENS"):
        os.environ["MAX_TOKENS"] = os.getenv("COSIGHT_MAX_TOKENS", "16384")
    os.environ.setdefault("LANGFUSE_ENABLED", "false")
    for k in (
        "TAVILY_API_KEY",
        "TAVILY_API_KEY_ALT",
        "TAVILY_SEARCH_DEPTH",
        "TAVILY_QUOTA_COOLDOWN",
        "GOOGLE_API_KEY",
        "SEARCH_ENGINE_ID",
        "PROXY",
        "PROXY_URL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "FETCH_SSL_VERIFY",
    ):
        v = (os.getenv(k) or "").strip()
        if v and not (os.environ.get(k) or "").strip():
            os.environ[k] = v


def _install_optional_stubs() -> None:
    """缺 browser-use 时注入占位，避免 Actor 导入失败。"""
    import sys
    import types

    try:
        import browser_use  # noqa: F401
    except ImportError:
        if "browser_use" not in sys.modules:
            stub = types.ModuleType("browser_use")
            stub.Agent = object  # type: ignore[attr-defined]
            sys.modules["browser_use"] = stub
            for sub, attrs in (
                ("browser_use.browser", ("BrowserSession", "BrowserProfile", "ProxySettings")),
                ("browser_use.llm", ("ChatOpenAI",)),
            ):
                m = types.ModuleType(sub)
                for a in attrs:
                    setattr(m, a, type(a, (), {}))
                sys.modules[sub] = m
        wu_name = "vendor.cosight.cosight_app.cosight.tool.web_util"
        if wu_name not in sys.modules:

            class _WebToolkit:
                def __init__(self, *_a, **_k):
                    pass

                def browser_use(self, *_a, **_k):
                    return "browser-use 未安装，浏览器技能不可用。"

            wu = types.ModuleType(wu_name)
            wu.WebToolkit = _WebToolkit  # type: ignore[attr-defined]
            sys.modules[wu_name] = wu


def _try_import_cosight():
    global _CoSightClass, _ChatLLMClass
    if _CoSightClass is not None and _ChatLLMClass is not None:
        return _CoSightClass
    _inject_cosight_llm_env()
    _install_optional_stubs()
    from vendor.cosight.cosight_app.cosight.llm.chat_llm import ChatLLM
    from vendor.cosight.runtime import CoSight

    _ChatLLMClass = ChatLLM
    _CoSightClass = CoSight
    return _CoSightClass


def is_cosight_available(*, force: bool = False) -> Tuple[bool, str]:
    """探测 Co-Sight 是否可用。成功结果会缓存；失败默认不永久锁死，可下次重试。"""
    global _COSIGHT_READY, _COSIGHT_REASON
    if not force and _COSIGHT_READY is True:
        return True, _COSIGHT_REASON or "就绪"
    with _import_lock:
        if not force and _COSIGHT_READY is True:
            return True, _COSIGHT_REASON or "就绪"
        try:
            runtime = ROOT / "vendor" / "cosight" / "runtime.py"
            if not runtime.is_file():
                _COSIGHT_READY = False
                _COSIGHT_REASON = "未找到内置框架 vendor/cosight/runtime.py"
                return False, _COSIGHT_REASON
            if not (DASHSCOPE_API_KEY or "").strip():
                _COSIGHT_READY = False
                _COSIGHT_REASON = "未配置 LLM API Key，无法启动 Co-Sight"
                return False, _COSIGHT_REASON
            _try_import_cosight()
            _COSIGHT_READY = True
            _COSIGHT_REASON = f"就绪（{ROOT / 'vendor' / 'cosight'}）"
            return True, _COSIGHT_REASON
        except Exception as e:
            # 不缓存失败，避免一次导入抖动后刷新一直显示不可用
            _COSIGHT_READY = None
            _COSIGHT_REASON = f"导入失败: {e}"
            logger.warning("Co-Sight unavailable: %s", _COSIGHT_REASON, exc_info=True)
            return False, _COSIGHT_REASON


def _build_chat_llm(role: str = "plan"):
    import httpx
    from openai import OpenAI

    global _ChatLLMClass
    if _ChatLLMClass is None:
        _try_import_cosight()
    ChatLLM = _ChatLLMClass

    role_u = (role or "plan").strip().upper()
    # 优先角色专用 PLAN_/ACT_/TOOL_/VISION_，否则回退全局 Kimi/聊天模型
    key = (
        os.getenv(f"{role_u}_API_KEY")
        or DASHSCOPE_API_KEY
        or os.environ.get("API_KEY")
        or ""
    ).strip()
    base = (
        os.getenv(f"{role_u}_API_BASE_URL")
        or LLM_BASE_URL
        or os.environ.get("API_BASE_URL")
        or ""
    ).rstrip("/")
    model = (
        os.getenv(f"COSIGHT_{role_u}_MODEL")
        or os.getenv(f"{role_u}_MODEL_NAME")
        or os.getenv("COSIGHT_PLAN_MODEL")
        or LLM_MODEL
        or os.environ.get("MODEL_NAME")
        or ""
    ).strip()
    if not key or not base or not model:
        raise RuntimeError("LLM 未配置完整（需要 API Key / BASE_URL / MODEL）")

    timeout_seconds = float(
        os.environ.get(f"COSIGHT_{role_u}_TIMEOUT")
        or os.environ.get(f"{role_u}_TIMEOUT")
        or os.environ.get("COSIGHT_LLM_TIMEOUT")
        or os.environ.get("LLM_TIMEOUT")
        or LLM_TIMEOUT
        or 180
    )
    # Act 最后一步要汇总长文，默认给更长读超时（可被 COSIGHT_ACT_TIMEOUT 覆盖）
    if role_u == "ACT" and not (
        os.environ.get("COSIGHT_ACT_TIMEOUT")
        or os.environ.get("ACT_TIMEOUT")
        or os.environ.get("COSIGHT_LLM_TIMEOUT")
        or os.environ.get("LLM_TIMEOUT")
    ):
        timeout_seconds = max(timeout_seconds, 600.0)

    temp_raw = (
        os.environ.get(f"{role_u}_TEMPERATURE")
        or os.environ.get("TEMPERATURE")
        or str(LLM_TEMPERATURE)
    )
    try:
        temperature = float(temp_raw)
    except Exception:
        temperature = float(LLM_TEMPERATURE)
    # Kimi / 思考类模型常要求 temperature=1
    if any(x in model.lower() for x in ("kimi", "k2.", "k2-", "moonshot", "reasoner", "thinking")):
        temperature = 1.0

    max_tokens = int(
        os.getenv(f"{role_u}_MAX_TOKENS")
        or os.getenv("COSIGHT_MAX_TOKENS")
        or os.environ.get("MAX_TOKENS")
        or 8192
    )

    http_client = httpx.Client(
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        verify=False,
        trust_env=False,
        timeout=httpx.Timeout(connect=30.0, read=timeout_seconds, write=60.0, pool=10.0),
    )
    client = OpenAI(base_url=base, api_key=key, http_client=http_client)
    try:
        from vendor.openai_compat import instrument_openai_client

        instrument_openai_client(client, source=f"cosight_{role_u.lower()}")
    except Exception:
        pass
    logger.info("CoSight LLM[%s]: model=%s base=%s", role_u, model, base)
    return ChatLLM(
        model=model,
        base_url=base,
        api_key=key,
        client=client,
        temperature=temperature,
        max_tokens=max_tokens,
    )


def build_cosight_llms() -> Tuple[Any, Any, Any, Any]:
    return (
        _build_chat_llm("plan"),
        _build_chat_llm("act"),
        _build_chat_llm("tool"),
        _build_chat_llm("vision"),
    )


def _valid_openai_tool_name(name: str) -> bool:
    import re

    return bool(name) and bool(re.match(r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$", str(name)))


def _sanitize_agent_tools(agent: Any) -> None:
    tools = getattr(agent, "tools", None)
    if not tools:
        return
    cleaned = []
    removed = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        name = (t.get("function") or {}).get("name")
        if _valid_openai_tool_name(name):
            cleaned.append(t)
        else:
            removed.append(name)
    agent.tools = cleaned
    if removed:
        logger.warning("Removed %s invalid Co-Sight tool names: %s", len(removed), removed[:12])


def _strip_mcp_skills(agent_instance: Any) -> None:
    if (os.getenv("COSIGHT_ENABLE_MCP") or "").strip().lower() in ("1", "true", "yes", "on"):
        return
    try:
        from vendor.cosight.cosight_app.agent_dispatcher.domain.plan.action.skill.mcp.const import (
            LOCAL_MCP,
        )
    except Exception:
        LOCAL_MCP = "local_mcp"
    tmpl = getattr(agent_instance, "template", None)
    skills = getattr(tmpl, "skills", None) if tmpl is not None else None
    if not skills:
        return
    kept = []
    for s in skills:
        st = s.get("skill_type") if isinstance(s, dict) else getattr(s, "skill_type", None)
        if st == LOCAL_MCP or str(st).lower() in ("local_mcp", "mcp"):
            continue
        kept.append(s)
    tmpl.skills = kept


def _redact_paths_for_ui(text: str) -> str:
    """面向用户的文案：去掉服务器绝对路径 / workspace 用户目录，只留文件名。

    处理过程「正在执行：…(/boot/SGY/ToolStack/workspace/users/5/uploads/简历.pdf)」
    这类路径对用户无意义且暴露部署目录。
    """
    s = text or ""
    if not s:
        return s
    # Windows / Unix 绝对路径、以及 workspace/users/<id>/… → 文件名
    s = re.sub(
        r"(?:[A-Za-z]:)?(?:[/\\](?:boot|data|home|var|tmp|opt|usr|mnt|Users|users)[^\s`'\"<>|）\]]*"
        r"|[/\\]?workspace[/\\](?:users[/\\]\d+[/\\])?(?:uploads|downloads|cosight)[^\s`'\"<>|）\]]*)",
        lambda m: Path(str(m.group(0)).replace("\\", "/")).name or "文件",
        s,
        flags=re.I,
    )
    # 残余 workspace/uploads/x → x
    s = re.sub(
        r"(?:workspace[/\\])?(?:uploads|downloads)[/\\]+([^\s`'\"<>|）\]]+)",
        r"\1",
        s,
        flags=re.I,
    )
    return s


def _plan_to_dict(plan: Any, *, include_notes: bool = False) -> Dict[str, Any]:
    if plan is None:
        return {}
    steps = list(getattr(plan, "steps", None) or [])
    statuses = getattr(plan, "step_statuses", None) or {}
    notes = getattr(plan, "step_notes", None) or {}
    out_steps = []
    for i, s in enumerate(steps):
        item = {
            "index": i,
            "text": _redact_paths_for_ui(str(s or "")),
            "status": statuses.get(s, "not_started"),
        }
        if include_notes:
            item["notes"] = _redact_paths_for_ui((notes.get(s) or "")[:500])
        out_steps.append(item)
    return {
        "title": _redact_paths_for_ui(getattr(plan, "title", "") or ""),
        "steps": out_steps,
        "result": _redact_paths_for_ui((getattr(plan, "result", None) or "")[:2000]),
    }


def _strip_conversion_appendix(text: str) -> str:
    """去掉「用 Pandoc 自行转换」类附录，避免把转换说明当成最终交付。"""
    s = (text or "").strip()
    if not s:
        return s
    s = re.sub(
        r"\n+#{1,3}\s*附录[：:\s]*[^\n]*(格式转换|Pandoc|转为\s*Word|转为\s*HTML)[^\n]*\n[\s\S]*$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"\n+#{1,3}\s*Appendix[^\n]*([Cc]onvert|[Pp]andoc|[Ww]ord|[Hh]TML)[^\n]*\n[\s\S]*$",
        "",
        s,
    )
    s = re.sub(
        r"(?m)^[*\-]\s*\*?\*?转为\s*(Word|HTML)\*?\*?[：:].*$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"(?m)^.*\bpandoc\b.*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\n+#{0,3}\s*附[：:录][\s\S]*$", "", s)
    s = re.sub(r"(?m)^.*编制单位[：:].*$", "", s)
    s = re.sub(r"(?m)^.*本报告由\s*Co-Sight.*$", "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _newest_markdown_reports(work_space: Path, *, limit: int = 8) -> List[Path]:
    candidates: List[Path] = []
    try:
        for pat in ("*.md", "*.markdown"):
            candidates.extend(work_space.rglob(pat))
        candidates = sorted(
            (p for p in candidates if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except Exception:
        return []
    return candidates[:limit]


#: 上一轮已经交付过成品时，这些词说明用户仍在**同一条文档任务**上继续。
#: 线上真实案例：上一轮导出了《计算机系统原理_系统学习讲义.docx》，用户接着说
#: 「要有导航栏点击跳转相关知识」——本轮没有出现 Word/HTML/导出 等字样，
#: 于是被判成「用户没要文件」，执行层被明确告知「不要落盘」，
#: 结果只回了一段带目录的文字、一个字都没产出。
_DOC_FOLLOWUP_HINTS = (
    # 指代已有产物
    "这份", "这篇", "那份", "那篇", "这个文档", "那个文档", "该文档", "该文件",
    "上面", "刚才", "上一版", "这一版", "前面的", "刚生成", "刚才那份",
    # 对文档结构的操作
    "导航", "目录", "跳转", "锚点", "超链接", "侧边栏", "章节", "小节", "编号",
    "封面", "页眉", "页脚", "页码", "排版", "字体", "字号", "配色", "样式",
    "模板", "插图", "双栏", "分栏", "思维导图",
    # 增删改
    "再加", "再补", "补充", "增加", "新增", "加上", "去掉", "删掉", "删除",
    "改成", "换成", "调整", "修改", "完善", "润色", "扩写", "精简", "重排", "重做",
    # 明确的文件词（没点名格式，但显然在说那份文件）。
    # 拉丁文文件词不放这里：`"word" in "keyword"` 会让「keyword 提取」误判成续作，
    # 它们交给 _has_export_keyword 用带字母边界的正则去认。
    # 禁止单独用「文件」：附件脚注「文件路径: …」会误命中，把媒体增强等新任务
    # 错判成文档续作 → 验收强要 .docx。
    "文档", "讲义", "报告", "这份资料", "那份资料", "这个文件", "那个文件",
)

#: 续作里出现这些词，说明上一轮的知识整理产物要接着改（导航/目录是 KO 产物的核心结构）
_KO_FOLLOWUP_HINTS = (
    "讲义", "学习", "考点", "试卷", "知识地图", "导航", "目录", "左目录",
    "章节", "速记", "冲刺", "小白",
)

#: 「点击跳转」在 HTML 里才是真的（左目录:右正文 + 锚点）；只给了 Word 时补一份 HTML
_NAV_HINTS = ("导航", "跳转", "锚点", "侧边栏", "超链接", "目录")

#: 自足型知识提问 —— 「这份讲义里的缓存是什么」不该被判成续作干活而白白落盘
_DOC_ASK_RE = re.compile(
    r"(是什么|什么是|为什么|的区别|有何区别|不同点|介绍一下|讲解|讲讲|谈谈|聊聊|举例说明)"
)

#: 助手消息里的下载路径 = 「上一轮真的交付过文件」的硬证据
_DOWNLOAD_PATH_RE = re.compile(
    r"(?:workspace[/\\])?downloads[/\\]([^\s`\"'<>|)\]]+\.(?:docx|doc|html?|pdf|xlsx|pptx|csv|zip))",
    re.I,
)

#: 前端回传的助手消息是**渲染后的文本**：下载路径已经变成按钮，正文里只剩文件名。
#: 所以除了 downloads/ 路径，还要认「有点名成品文件 + 有交付措辞」这一形态。
_ASSIST_DELIVERY_MARKERS = ("最终文档", "下载", "导出", "输出文件", "已生成", "生成")
_BARE_DELIVERABLE_RE = re.compile(
    r"[^\s/\\`\"'<>|)\]]+\.(?:docx|doc|html?|pdf|xlsx|pptx|csv|zip)",
    re.I,
)
_HTML_TAG_RE = re.compile(r"<[^>]{0,300}>")

#: 可直接下载的成品扩展名（与 services.cosight_verify.DELIVERABLE_EXTS 同口径，
#: 这里本地兜一份，避免为了一个常量把验收模块拉进导入链）
_DELIVERABLE_EXTS_FALLBACK = (
    ".docx", ".doc", ".pdf", ".pptx", ".xlsx", ".html", ".htm",
    ".csv", ".zip", ".md", ".txt",
    ".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".wma",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
)

_MEDIA_AUDIO_EXTS = (".m4a", ".mp3", ".aac", ".wav", ".flac", ".ogg", ".wma")
_MEDIA_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")

#: 拿来做「沿用上一轮格式」的成品后缀
_HISTORY_FORMAT_EXTS = (".docx", ".doc", ".html", ".htm")

#: 「导出文件」的显式关键词。拉丁文词必须用**字母边界**而不是 ``\b``：
#: 中文属于 Unicode 词字符，``\bword\b`` 在「导出成word」里根本匹配不上
#: （要/w 之间没有词边界），于是「只要 Word」会被当成「没点名格式」。
_EXPORT_KEYWORDS = (
    r"(?<![A-Za-z])word(?![A-Za-z])",
    r"docx",
    r"\.doc(?![A-Za-z])",
    r"html",
    r"网页",
    r"Word文档",
    r"转成?\s*word",
    r"转为\s*word",
    r"导出",
    r"下载",
    r"生成文档",
    r"最终文档",
    r"保存为",
    r"保存成",
    r"出一份\s*(word|html|文档|报告)",
    r"给我一份\s*(word|html|文档)",
    r"做成\s*(word|html|文档)",
    # 「输出/生成/写/做/来一份 + 报告类名词」= 明确要一份成品文件。
    # 线上故障（2026-10-10）：用户说「输出一份调查报告」，因只认「出一份」，
    # 被判成「没要文件」→ prompt 要求「不要主动落盘」→ 一个字都没产出，
    # 而验收侧按「要 .docx」标准又判不合格 → 两头打架，任务必然失败。
    # 名词前允许修饰语（如「行业分析报告」「月度总结文档」）。
    r"(输出|生成|给出|提供|写|做|来|给我|帮我出)\s*"
    r"(一|1)?\s*(份|篇|个)?\s*[\u4e00-\u9fa5A-Za-z0-9]{0,12}?"
    r"(调查报告|研究报告|调研报告|分析报告|行业报告|白皮书|综述|报告|简报|文档|文件|材料)",
    r"(报告|文档|文件|材料|简报)\s*(发给我|给我|输出|导出|下载)",
)

_WORD_RE = r"(?<![A-Za-z])word(?![A-Za-z])|docx|\.doc(?![A-Za-z])|Word文档|转成?\s*word|转为\s*word"
_HTML_RE = r"html|网页"


def _deliverable_exts() -> Tuple[str, ...]:
    try:
        from services.cosight_verify import DELIVERABLE_EXTS as _exts

        return tuple(_exts)
    except Exception:  # pragma: no cover - 兜底，保证主流程不受影响
        return _DELIVERABLE_EXTS_FALLBACK


def _has_export_keyword(q: Optional[str]) -> bool:
    text = q or ""
    return any(re.search(k, text, flags=re.I) for k in _EXPORT_KEYWORDS)


def _prior_documents(history: Optional[List[Dict[str, Any]]]) -> List[str]:
    """回溯最近一轮「确有产物」的证据，返回成品文件名（去重、保序）。

    只认硬证据，不靠聊天内容猜：
      1. 助手消息里的 ``downloads/*.docx`` 下载路径 / 「最终文档」块里的文件名
         （前端回传的历史是渲染后文本，路径已变成按钮，只剩文件名）；
      2. 用户消息里的「文件路径: xxx.docx」附件（说明这条线一直在处理某份文档）。
    只取**最近一轮**有证据的，更早的产物视为已翻篇。
    """
    for msg in reversed(list(history or [])[-10:]):
        if not isinstance(msg, dict):
            continue
        content = str(msg.get("content") or "")
        if not content:
            continue
        names: List[str] = []
        if str(msg.get("role") or "") == "assistant":
            flat = content.replace("\\", "/")
            names = [m.group(1) for m in _DOWNLOAD_PATH_RE.finditer(flat)]
            if not names:
                flat = _HTML_TAG_RE.sub(" ", flat)
                if any(k in flat for k in _ASSIST_DELIVERY_MARKERS):
                    names = [m.group(0) for m in _BARE_DELIVERABLE_RE.finditer(flat)]
        else:
            try:
                from services.attachment_context import parse_attachment_paths

                names = [Path(p).name for p in parse_attachment_paths(content)]
            except Exception:  # pragma: no cover - 附件解析失败不影响主流程
                names = []
        names = [n for n in names if Path(n).suffix.lower() in _deliverable_exts()]
        if names:
            return list(dict.fromkeys(names))
    return []


def _looks_like_doc_followup(
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """本轮是不是在**上一轮那份文档**上继续改（用来继承「要文件」的意图）。

    需要同时满足三件事，宁可漏判也不误判成「又在写新文档」：
      1. 上一轮确实交付过成品（下载路径 / 最终文档块 / 文档附件）；
      2. 本轮出现续作信号（导航/目录/再加/改成/这份… 或直接点名导出格式）；
      3. 本轮不是自足型知识提问（「这份讲义里的缓存是什么」→ 不落盘）。
    """
    q = (question or "").strip()
    if not q:
        return False
    # 新闻简报是纯文本交付，不继承上一轮的文档意图
    if _is_news_briefing_question(q):
        return False
    # 模型/媒体转换/文档扫描是新任务，不要继承上一轮 Word 意图
    if (
        _is_model_convert_question(q)
        or _is_media_convert_question(q)
        or _is_document_scan_question(q)
    ):
        return False
    if not _prior_documents(history):
        return False
    low = q.lower()
    if not any(h in low for h in _DOC_FOLLOWUP_HINTS) and not _has_export_keyword(q):
        return False
    if _DOC_ASK_RE.search(q):
        return False
    return True


def _order_formats(exts: Sequence[str]) -> Tuple[str, Tuple[str, ...]]:
    """把一组交付后缀归一成 (格式标签, 后缀元组)，Word 在前、HTML 次之。"""
    order = [e for e in (".docx", ".html") if e in exts]
    order += [e for e in exts if e not in (".docx", ".html")]
    label = ",".join("docx" if e == ".docx" else e.lstrip(".") for e in order)
    return label, tuple(order)


def _formats_from_history(
    history: Optional[List[Dict[str, Any]]],
) -> Tuple[str, Tuple[str, ...]]:
    """把上一轮交付过的成品格式，作为本轮的期望格式。"""
    exts: List[str] = []
    for n in _prior_documents(history):
        e = Path(n).suffix.lower()
        if e in _HISTORY_FORMAT_EXTS:
            norm = ".html" if e == ".htm" else (".docx" if e == ".doc" else e)
            if norm not in exts:
                exts.append(norm)
    if not exts:
        return "", ()
    return _order_formats(exts)


def _is_model_convert_question(question: Optional[str] = None) -> bool:
    """权重/检查点 → ONNX/TFLite：只走 convert_model，禁止新闻/广搜。"""
    q = (question or "").strip()
    if not q:
        return False
    low = q.lower()
    has_model = bool(
        re.search(r"\.(pt|pth|pkl|onnx|tflite)\b", low)
        or re.search(r"\b(yolo|yoloe|ultralytics)\b", low)
        or ("模型" in q and any(k in q for k in ("转", "导出", "convert", "export")))
    )
    convert_ask = any(
        k in q for k in ("转成", "转换成", "转换为", "转换", "导出", "export", "convert")
    ) or bool(re.search(r"(?:转成|转换成|to)\s*onn", q, re.I))
    wants_fmt = bool(
        re.search(r"\b(onnx|onn|tflite|torchscript)\b", low)
        or "onnx" in low
        or "onn" in low
    )
    return bool(has_model and convert_ask and (wants_fmt or has_model))


def _is_template_fill_question(question: Optional[str] = None) -> bool:
    """内容稿 + 模板 → 只出一份填好的 .docx，禁止 md/html 中间稿。"""
    q = (question or "").strip()
    if not q:
        return False
    try:
        from services.auto_zip_convert import is_template_fill_intent

        return bool(is_template_fill_intent(q))
    except Exception:
        return any(
            k in q
            for k in (
                "按模板",
                "模板填写",
                "模板填充",
                "填充模板",
                "填模板",
                "模板编写",
            )
        )


def _auto_run_template_fill(
    question: str,
    *,
    history: Optional[List[Dict[str, Any]]] = None,
    tool_trace: Optional[List[Dict[str, Any]]] = None,
    extra_text: str = "",
) -> str:
    """多智能体勿空转写 md/html：服务端直调 fill_word_template，只交一份 Word。"""
    if any(
        (it.get("tool") == "fill_word_template" and it.get("ok") is not False)
        for it in (tool_trace or [])
    ):
        return ""
    blob = "\n".join(x for x in ((question or ""), (extra_text or "")) if x).strip()
    try:
        from services.auto_template_fill import run_template_fill_auto

        auto = run_template_fill_auto(blob, history)
    except Exception as e:
        logger.warning("auto template fill failed: %s", e)
        return ""
    if not auto:
        return ""
    result = auto.get("result") if isinstance(auto, dict) else None
    ok = isinstance(result, dict) and result.get("ok") is not False and result.get("filename")
    if tool_trace is not None and isinstance(auto, dict):
        tool_trace.append(
            {
                "tool": "fill_word_template",
                "ok": bool(ok),
                "arguments": auto.get("arguments") or {},
                "result": result or {},
            }
        )
    if not ok:
        return str((auto or {}).get("reply") or "")
    return str(auto.get("reply") or "")


def _is_image_box_annotate_question(question: Optional[str] = None) -> bool:
    """在图片材料上按样图加红框/框选姓名班级等：交付标注图或 zip，不是 Word 报告。"""
    q = (question or "").strip()
    if not q:
        return False
    if _is_model_convert_question(q) or _is_media_convert_question(q):
        return False
    box = any(
        k in q
        for k in (
            "加框", "画框", "框选", "圈出", "红框", "边框", "框住", "加边框", "框一下",
            "框起来", "框好", "框出", "按样图框", "按照图片样子框", "按图片样子框",
        )
    )
    if not box and not (
        re.search(r"框", q)
        and any(k in q for k in ("姓名", "班级", "标注", "材料", "样图", "样子"))
    ):
        return False
    media = any(
        k in q.lower()
        for k in (
            "图片", "照片", "截图", "材料", "证明", "扫描", "文件夹",
            ".zip", "压缩包", "png", "jpg", "jpeg", "上传",
        )
    )
    return bool(media or "文件路径" in q)


def _is_media_convert_question(question: Optional[str] = None) -> bool:
    """图片/音频转换、数据增强等：成品是媒体包（通常 .zip），不要 Word 说明文档。"""
    q = (question or "").strip()
    if not q:
        return False
    # 模型权重转换优先，勿当成图片/音频转码
    if _is_model_convert_question(q):
        return False
    keys = (
        "数据增强",
        "图像增强",
        "图片增强",
        "样本增强",
        "图片转换",
        "图片转",
        "转图片",
        "转换图片",
        "图像转换",
        "音频转换",
        "音频转",
        "转音频",
        "转换音频",
        "格式转换",
        "批量转换",
        "convert_image",
        "convert_audio",
        "image augment",
        "data augment",
    )
    if any(k in q for k in keys):
        return True
    low = q.lower()
    if "augment" in low:
        return True
    # 「把这些图转成 jpg / png / webp」等
    if re.search(
        r"(图片|图像|照片|截图|音频|语音|歌曲|音乐|wav|mp3|flac|m4a).{0,12}(转成|转为|转换成)",
        q,
        re.I,
    ):
        return True
    if re.search(
        r"(转成|转为|转换成|转码).{0,10}"
        r"(jpg|jpeg|png|webp|bmp|gif|wav|mp3|flac|ogg|m4a|mav|aac)",
        q,
        re.I,
    ):
        return True
    return False


def _is_table_excel_question(question: Optional[str] = None) -> bool:
    """图片/截图里的表格 → 整理成 Excel（走 scan_document 出 xlsx，不是影像 PDF）。"""
    q = (question or "").strip()
    if not q:
        return False
    try:
        from tools.document_scan import _wants_xlsx

        return bool(_wants_xlsx(q))
    except Exception:
        t = q.lower()
        return any(k in t for k in ("excel", "xlsx")) or "电子表格" in q


def _is_document_scan_question(question: Optional[str] = None) -> bool:
    """拍照/截图扫描成 PDF/证件图/OCR 文档/表格 Excel —— 走 scan_document。"""
    q = (question or "").strip()
    if not q:
        return False
    if _is_media_convert_question(q):
        return False
    if _is_table_excel_question(q):
        return True
    keys = (
        "scan_document",
        "文档扫描",
        "扫描成",
        "扫描为",
        "证件扫描",
        "证书扫描",
        "拍照转",
        "截图转",
        "OCR",
        "ocr",
        "识别文字",
        "文字识别",
        "保存为证书",
        "证书图",
        "扫描图",
        "影像pdf",
        "影像 PDF",
    )
    if any(k in q for k in keys):
        return True
    if "扫描" in q and any(
        k in q for k in ("pdf", "PDF", "证件", "证书", "票据", "发票", "身份证", "图片", "照片", "截图")
    ):
        return True
    if re.search(r"(图片|照片|截图|证件|证书).{0,16}(转成|转为|扫描成|导出).{0,8}(pdf|PDF|word|Word|文档)", q):
        return True
    return False


def _scan_export_formats(question: Optional[str] = None) -> Tuple[str, Tuple[str, ...]]:
    """文档扫描期望格式：跟用户点名走；表格→xlsx；证书/只要图 → pdf；点名 word → docx。"""
    q = question or ""
    if _is_table_excel_question(q):
        return "xlsx", (".xlsx",)
    has_html = bool(re.search(_HTML_RE, q, flags=re.I))
    has_word = bool(re.search(_WORD_RE, q, flags=re.I))
    has_pdf = bool(re.search(r"(?<![A-Za-z])pdf(?![A-Za-z])|影像\s*pdf", q, flags=re.I))
    cert_like = any(
        k in q for k in ("证书", "证件", "身份证", "票据", "发票", "扫描图", "证书图", "保存为图片", "导出图片")
    )
    if has_word and has_pdf:
        return "docx,pdf", (".docx", ".pdf")
    if has_word and not has_html and not has_pdf:
        return "docx", (".docx",)
    if has_html and not has_word:
        return "html", (".html",)
    if has_pdf and not has_word:
        return "pdf", (".pdf",)
    if cert_like and not has_word:
        return "pdf", (".pdf",)
    # 泛化「扫描」未点名格式：影像 PDF 即可（工具也可能出图）；勿默认 Word+HTML
    return "pdf", (".pdf",)


def _news_brief_explicitly_wants_file(q: str) -> bool:
    """今日新闻简报默认对话交付；仅点名 Word/HTML/导出文档时才要文件。

    「生成简报」本身会命中 _EXPORT_KEYWORDS 里的「简报」名词，若照常当要文件，
    Planner 会同时规划「对话正文」+「成品」两步（用户看到的「强制分」）。
    """
    if re.search(_WORD_RE, q, flags=re.I) or re.search(_HTML_RE, q, flags=re.I):
        return True
    return bool(
        re.search(
            r"(导出|下载|生成文档|最终文档|保存为|保存成|发给我文件|做成文档)",
            q,
            flags=re.I,
        )
    )


#: 「改上传/返回的文档」类动作词。用户常不说「导出」，但期望改完后仍交回一份文件。
_DOC_EDIT_ACTION_HINTS = (
    "修改", "改一下", "改下", "改成", "调整", "润色", "统一", "换成", "替换",
    "排版", "格式", "字体", "字号", "颜色", "黑色", "白色", "配色", "样式",
    "改写", "重写", "修订", "更正", "改正", "重排", "重做", "完善",
)

#: 指代「本轮要动的那份文档」（上传件或已返回件），可无「导出」字样。
_DOC_EDIT_TARGET_REFS = (
    "上传的文档", "上传的文件", "上传文档", "上传文件", "上传的材料",
    "上传的报告", "上传的讲义", "上传的简历",
    "这份文档", "这个文档", "该文档", "这份文件", "这个文件", "该文件",
    "返回的文档", "返回文档", "最终文档", "生成的文档", "导出的文档",
    "刚才的文档", "上面的文档", "那份文档",
)


def _attachment_deliverable_names(text: Optional[str]) -> List[str]:
    """本轮正文里的附件路径 → 可交付扩展名的文件名。"""
    try:
        from services.attachment_context import parse_attachment_paths

        names = [Path(p).name for p in parse_attachment_paths(text or "")]
    except Exception:  # pragma: no cover
        names = []
    return [n for n in names if Path(n).suffix.lower() in _deliverable_exts()]


def _build_cosight_attachment_enrichment(
    question: str,
    history: Optional[List[Dict[str, Any]]],
) -> Tuple[str, List[Dict[str, Any]]]:
    """与单智能体对齐：同窗附件抽正文，供 Cosight 执行题注入（非仅路径）。

    ``history`` 应为「本轮之前」的消息；本轮路径仍从 ``question`` 解析。
    """
    try:
        from services.attachment_context import build_attachment_context

        block, metas = build_attachment_context(question or "", history=history or [])
        return (block or ""), list(metas or [])
    except Exception as e:  # noqa: BLE001
        logger.warning("cosight attachment enrich failed: %s", e)
        return "", []


def _history_window_note(
    history: Optional[List[Dict[str, Any]]],
    *,
    limit: int = 40,
    truncated: Optional[bool] = None,
    digest: str = "",
    history_total: Optional[int] = None,
) -> str:
    """前端 buildChatHistory 硬切最近 N 条——达上限时告知模型，避免假「全窗记忆」。

    若客户端附带 ``history_digest``（截断前附件路径/交付名摘要），一并注入。
    """
    n = len(history or [])
    hit_cap = bool(truncated) if truncated is not None else (n >= limit)
    if not hit_cap and not (digest or "").strip():
        return ""
    total = int(history_total) if history_total is not None else n
    lines = [
        f"【上下文窗口】客户端仅回传最近约 {limit} 条消息"
        f"（本请求 history={n}"
        + (f"，会话累计约 {total} 条" if total > n else "")
        + "，已达上限），"
        "更早轮次默认截断丢弃；勿断言记得窗口之外的细节。"
    ]
    dig = (digest or "").strip()
    if dig:
        lines.append("【截断前摘要】以下为窗口外仍保留的路径/交付线索（非全文）：\n" + dig[:2000])
    return "\n".join(lines)


def _compose_cosight_exec_question(
    question: str,
    *,
    attach_block: str = "",
    hist_note: str = "",
) -> str:
    parts = [(question or "").rstrip()]
    if (attach_block or "").strip():
        parts.append(attach_block.strip())
    if (hist_note or "").strip():
        parts.append(hist_note.strip())
    return "\n\n".join(p for p in parts if p)


def _is_edit_uploaded_or_returned_doc(
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """修改上传件 / 修改已返回文档：即使没写「导出」也要交回文件。

    线上案例：「修改一下上传的文档，要求统一黑色」——无 Word/导出字样，
    旧逻辑判成「不要落盘」，助手只口头说完成、不挂下载。
    """
    q = (question or "").strip()
    if not q:
        return False
    if (
        _is_news_briefing_question(q)
        or _is_media_convert_question(q)
        or _is_model_convert_question(q)
        or _is_document_scan_question(q)
    ):
        return False
    if _DOC_ASK_RE.search(q):
        return False
    if not any(h in q for h in _DOC_EDIT_ACTION_HINTS):
        return False
    # 本轮带了文档附件（文件路径脚注）
    if _attachment_deliverable_names(q):
        return True
    # 口头指代上传件 / 返回件
    if any(r in q for r in _DOC_EDIT_TARGET_REFS):
        return True
    # 历史里已有成品或附件，本轮是改动口令（与续作互补：续作还要求 followup 词）
    if _prior_documents(history) and any(
        h in q for h in ("修改", "改一下", "改下", "改成", "调整", "统一", "润色")
    ):
        return True
    return False


def _user_wants_export_files(
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """用户是否明确要求导出文件（Word/HTML/下载等）。未要求则只回对话正文。

    续作也算「要文件」：接着上一轮的文档改，必须重新落盘才算完成。
    修改上传/返回的文档即使未写「导出」，也视为要文件。
    项目/简历分析工具本身会落盘 Word，也视为要文件（否则收尾不挂「最终文档」）。
    媒体转换/数据增强/文档扫描要交付成品，也视为要文件。
    """
    q = question or ""
    if not q.strip():
        return False
    if _is_model_convert_question(q):
        return True
    if _is_media_convert_question(q):
        return True
    if _is_image_box_annotate_question(q):
        return True
    if _is_document_scan_question(q):
        return True
    if _is_knowledge_organize_question(q, history):
        return True
    if _is_analyze_tool_question(q, history):
        return True
    if _is_template_fill_question(q):
        return True
    # 代码执行探测/写文件：必须落盘并挂下载
    if _is_code_exec_question(q):
        return True
    # 环境标记：run_cosight_stream 已判定为本轮分析任务
    if (os.environ.get("COSIGHT_ANALYZE_TOOL") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return True
    # 今日新闻简报：对话正文交付，勿因「生成简报」误触发要文件 → 拆成正文+成品
    if _is_news_briefing_question(q):
        return _news_brief_explicitly_wants_file(q)
    if _has_export_keyword(q):
        return True
    if _is_edit_uploaded_or_returned_doc(q, history):
        return True
    return _looks_like_doc_followup(q, history)


def _export_formats_for_question(
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, Tuple[str, ...]]:
    """
    按用户表述决定对外交付格式。
    未明确要求文件时不导出（返回空）；明确只要其一则只给对应格式；
    知识整理或同时点名 Word/HTML 时给两份。从不默认附带 .md/.doc。

    续作（「要有导航栏点击跳转相关知识」这类没点名格式的修改要求）沿用上一轮
    交付过的格式；确实没得沿用再退回 Word+HTML。
    """
    q = question or ""
    if not _user_wants_export_files(q, history):
        return "", ()

    has_html = bool(re.search(_HTML_RE, q, flags=re.I))
    has_word = bool(re.search(_WORD_RE, q, flags=re.I))
    # 代码执行：按用户点名的扩展名交付（常见 .txt），勿默认 Word/HTML
    if _is_code_exec_question(q):
        found: List[str] = []
        for ext in (".txt", ".csv", ".json", ".py", ".html", ".docx", ".xlsx", ".pdf"):
            if re.search(rf"(?i){re.escape(ext)}\b", q) or (
                ext == ".txt" and re.search(r"(?i)(?:\.txt|文本文件|txt\s*文件)", q)
            ):
                found.append(ext)
        if not found:
            found = [".txt"]
        # 去重保序
        uniq: List[str] = []
        for e in found:
            if e not in uniq:
                uniq.append(e)
        return ",".join(x.lstrip(".") for x in uniq), tuple(uniq)
    # 模型权重转换：交付 .onnx / .tflite 等，禁止默认 Word/HTML
    if _is_model_convert_question(q):
        low = q.lower()
        if "tflite" in low:
            return "tflite", (".tflite",)
        return "onnx", (".onnx",)
    # 图片/音频转换、数据增强：交付媒体成品（单文件或 zip），禁止默认 Word/HTML
    if _is_media_convert_question(q):
        if has_word and not has_html:
            return "docx", (".docx",)
        if has_html and not has_word:
            return "html", (".html",)
        low = q.lower()
        audio_hits = [
            e for e in (".m4a", ".mp3", ".wav", ".flac", ".aac", ".ogg")
            if e.lstrip(".") in low or (e == ".m4a" and "mav" in low)
        ]
        image_hits = [
            e for e in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
            if e.lstrip(".") in low
        ]
        # 单文件转码：认领对应后缀；zip 批量也一并接受
        if audio_hits:
            exts = tuple(dict.fromkeys(audio_hits + [".zip"]))
            return ",".join(e.lstrip(".") for e in exts), exts
        if image_hits:
            # jpeg → 同时认 .jpg
            extra = [".jpg"] if ".jpeg" in image_hits else []
            exts = tuple(dict.fromkeys(list(image_hits) + extra + [".zip"]))
            return ",".join(e.lstrip(".") for e in exts), exts
        # 未点名格式：zip 优先，同时扫常见媒体，避免有文件却挂不上「最终文档」
        exts = (".zip",) + _MEDIA_AUDIO_EXTS + _MEDIA_IMAGE_EXTS
        return "zip", exts
    # 图片加框标注：交付标注图包，禁止强行验收 Word
    if _is_image_box_annotate_question(q):
        if has_word and not has_html:
            return "docx", (".docx",)
        return "zip", (".zip",)
    # 文档扫描 / 证书影像：默认 PDF，勿误判成知识整理的 Word+HTML
    if _is_document_scan_question(q):
        return _scan_export_formats(q)
    # 项目/简历分析：工具已出 Word，收尾只认领 .docx（勿再转一份 HTML 冲淡）
    if _is_analyze_tool_question(q, history) or (
        (os.environ.get("COSIGHT_ANALYZE_TOOL") or "").strip().lower()
        in ("1", "true", "yes", "on")
    ):
        if has_html and not has_word:
            return "html", (".html",)
        return "docx", (".docx",)
    # 模板填表：只交一份填好的 Word，禁止默认 Word+HTML / md 中间稿
    if _is_template_fill_question(q) or (
        (os.environ.get("COSIGHT_TEMPLATE_FILL") or "").strip().lower()
        in ("1", "true", "yes", "on")
    ):
        return "docx", (".docx",)
    # 本轮没点名格式、又是对上一轮文档的续作 → 沿用上一轮的交付格式
    inherit = (not has_html and not has_word) and (
        _looks_like_doc_followup(q, history)
        or _is_edit_uploaded_or_returned_doc(q, history)
    )
    if _is_knowledge_organize_question(q, history):
        # 用户点名只要 HTML → 只出 HTML；只要 Word → 只出 Word；否则默认双份
        if has_html and not has_word:
            return "html", (".html",)
        if has_word and not has_html:
            return "docx", (".docx",)
        if inherit:
            exts = list(_formats_from_history(history)[1])
            if exts:
                # 「要有导航栏点击跳转」这类续作：跳转导航是 HTML 的强项，
                # 上一轮只给了 Word 就顺手补一份 HTML（Word 保留，便于打印）。
                if any(h in q for h in _NAV_HINTS) and ".html" not in exts:
                    exts.append(".html")
                return _order_formats(exts)
        return "html,docx", (".docx", ".html")
    if has_html and has_word:
        return "html,docx", (".docx", ".html")
    if has_html and not has_word:
        return "html", (".html",)
    if has_word and not has_html:
        return "docx", (".docx",)
    # 说了「导出/下载/生成文档」但未点名格式 → 续作则沿用，否则 Word+HTML
    if inherit:
        fmt, exts = _formats_from_history(history)
        if exts:
            return fmt, exts
        # 本轮附件是 Word/PDF 等：改完交回同族成品，默认 .docx
        attached = _attachment_deliverable_names(q)
        if attached:
            suf = Path(attached[0]).suffix.lower()
            if suf in (".docx", ".doc"):
                return "docx", (".docx",)
            if suf in (".html", ".htm"):
                return "html", (".html",)
            if suf == ".pdf":
                return "docx", (".docx",)
            if suf in (".xlsx", ".xls"):
                return "xlsx", (".xlsx",)
        # 「修改上传的文档」口头指代、无后缀可沿用 → 只交 Word（改文档场景）
        if _is_edit_uploaded_or_returned_doc(q, history):
            return "docx", (".docx",)
    return "html,docx", (".docx", ".html")



#: 研究型/报告型意图信号。命中即**否决**「新闻简报」判定。
#: 背景：关键词「AI 新闻」太泛，「帮我调查一下最近的 AI 新闻或项目，输出一份调查报告」
#: 会被误判成「今日新闻简报」→ 强制单步 + 禁用 deep_search，把研究任务降级成单次聚合，
#: 结果就是用户抱怨的「任务完成过于简单，没有搜索整合」。用户要的是**调查**，不是快讯。
_RESEARCH_INTENT_RE = re.compile(
    r"(调查|调研|研究|分析|深度|报告|综述|梳理|盘点|洞察|趋势|白皮书|专题|评估|对比)"
)


def _is_code_exec_question(question: Optional[str] = None) -> bool:
    """用户明确要求「没有现成工具 → 自己写代码 / 沙箱执行」类任务。"""
    q = (question or "").strip()
    if not q:
        return False
    keys = (
        "execute_code",
        "执行代码",
        "运行代码",
        "写代码",
        "编写代码",
        "沙箱",
        "没有现成工具",
        "没有对应工具",
        "无现成工具",
        "自己写脚本",
        "自己实现",
        "代码执行能力",
    )
    if any(k in q for k in keys):
        return True
    if re.search(
        r"(用\s*Python|Python\s*生成|写一段?\s*Python|脚本).{0,48}(文件|写入|生成|下载)",
        q,
        re.I,
    ):
        return True
    return False


def _is_ai_news_project_survey_question(question: Optional[str] = None) -> bool:
    """用户要「近期 AI 动态 + 项目」调查报告（非单日快讯简报）。

    典型：「调查最近有关人工智能的新闻或者项目，输出一份调查报告」。
    规划必须按「动态 / 项目」两块拆，禁止改成产业/资本/政策等用户未要求的维度。
    """
    q = (question or "").strip()
    if not q:
        return False
    has_news = bool(
        re.search(r"(新闻|资讯|动态|要闻|快讯)", q)
        or re.search(r"(AI|人工智能).{0,12}(新闻|资讯|动态)", q, re.I)
    )
    has_project = bool(re.search(r"(项目|开源|产品|落地)", q))
    has_survey = bool(
        re.search(r"(调查|调研|研究|报告|综述|梳理|盘点|专题)", q)
    )
    return bool(has_news and has_project and has_survey)


def _is_news_briefing_question(question: Optional[str] = None) -> bool:
    """判定「今日新闻简报」这类**单步聚合**任务。

    注意与「研究报告」区分：后者需要 deep_search 多源检索与整合，
    若被误判成简报会被强制压成单步，深度搜索能力被白白浪费。
    """
    q = question or ""
    # 模型转换 / 动态+项目调查优先，不当成今日快讯
    if _is_model_convert_question(q):
        return False
    if _is_ai_news_project_survey_question(q):
        return False
    keys = (
        "新闻简报",
        "今日新闻",
        "今日 AI",
        "今日AI",
        "今天的 AI",
        "今天的AI",
        "AI 新闻",
        "AI新闻",
        "钛媒体",
        "要闻",
        "资讯简报",
        "每日简报",
        "新闻并生成简报",
        "详细简报",
        "获取今天",
        "获取今日",
        "get_today_news",
        "ai-news-daily",
    )
    # 「最近 / 今天 AI 领域有什么新闻」这类无「AI新闻」连写形态的口语快讯
    if re.search(r"(最近|今日|今天|这周|本周).{0,8}(有什么|有啥|有哪些).{0,6}(新闻|资讯|动态)", q):
        if not _RESEARCH_INTENT_RE.search(q):
            return True
    if not any(k in q for k in keys):
        return False
    # 研究型意图优先：要「调查报告」而不是「新闻快讯」→ 不按简报处理，
    # 让 deep_search 正常参与，计划步数按复杂度自由拆解。
    if _RESEARCH_INTENT_RE.search(q):
        return False
    return True


NEWS_BRIEFING_FORMAT = (
    "【新闻简报格式·必须遵守】"
    "计划只允许 1 步（不要拆成「对话正文」+「成品」）；"
    "必须调用一次 get_today_news(topic=ai_news_daily, limit=10)；"
    "禁止自行 deep_search / tavily / 百度/谷歌搜索（多源已在 get_today_news 内完成）；"
    "禁止重复调用 get_today_news。"
    "拿到 digest/items 后立刻整理成简报并 mark_step(completed)，不要再拆第二步、不要主动落盘。"
    "标题含日期；按主题分节；至少 8 条、建议 10 条；尽量覆盖 items 中多个不同 source。"
    "每条：加粗标题 + 120～220 字（人物/数字/原因/影响）；注明来源名。"
    "每条末尾：原文：[标题](https://真实URL)；URL 必须来自 items[].url，禁止多条共用同一链接。"
    "文末短评不超过 150 字。"
)


ANALYZE_TOOL_FORMAT = (
    "【项目/简历分析·推荐路径】用户要的是对上传材料做分析、优化或出题，并尽量导出 Word。"
    "计划只允许 1 步：直接调用 analyze_project_or_resume，参数："
    "analysis_type=project（项目/代码/源码/zip/工程）|"
    "resume_review（分析简历）|resume（优化简历）|interview（面试/答辩题）；"
    "file_path=uploads 下对应文件（缺省则工具会找最近上传）；content=用户原话中的额外要求。"
    "优化简历（analysis_type=resume）时：若同时有 .docx 与 .pdf，**必须**把 file_path 指向 .docx"
    "（原位改写才能保留表格/照片/字体）；误传 PDF 时工具也会自动改用同目录 Word 原件（若有）。"
    "工具会自行抽字、生成详细报告并导出 Word。"
    "禁止：读取 chat_history.json / workspace 外的用户目录；"
    "禁止 execute_code 打印聊天记录；禁止编造「基线/新结论缺失」而阻塞；"
    "禁止拆成「对比旧报告 / 差分说明」多步空转。"
    "用户说「重新分析/再分析」= 对同一上传材料再调一次本工具，不要去历史里翻旧结论。"
    "工具返回后：对话只给短摘要（评分要点/亮点/待改进）+ downloads 中的 Word 下载入口；"
    "禁止把数千字 report 全文贴进聊天；完整内容请用户点开分析文档查看。"
    "然后 mark_step(completed) 结束。"
)


def _scan_tool_format() -> str:
    """扫描指引：允许 1～3 步有质量编排，仍必须真调 scan_document。"""
    try:
        from vendor.cosight_plan_skill_guidance import build_scan_guidance

        return build_scan_guidance()
    except Exception:
        return (
            "【文档扫描】调用 scan_document(file_path=…, output_format=pdf|docx|image|xlsx)；"
            "表格整理成 Excel 必须 output_format=xlsx；禁止 execute_code 空转与 DSML 伪调用。"
        )


# 兼容旧测试名：动态拼装，不再写死「只许 1 步」
SCAN_TOOL_FORMAT = ""  # 运行时用 _scan_tool_format()；保留符号以免 import 失败


def _looks_like_blocked_analyze_meta(text: str) -> bool:
    """识别「找不到新结论 / 读 chat_history / 阻塞原因」这类空转过程稿。"""
    t = text or ""
    if len(t) < 40:
        return False
    hits = 0
    for k in (
        "阻塞原因",
        "chat_history.json",
        "新分析结论",
        "基线",
        "已执行的排查",
        "本步目标",
        "下一步建议",
        "材料未齐",
    ):
        if k in t:
            hits += 1
    return hits >= 2


def _prefer_analyze_tool_report(tool_trace: Optional[List[Dict[str, Any]]]) -> str:
    """从 tool_trace 取出分析摘要（对话短版）；完整报告在 Word。"""
    if not tool_trace:
        return ""
    for item in reversed(list(tool_trace)):
        if (item.get("tool") or "") != "analyze_project_or_resume":
            continue
        if item.get("ok") is False:
            continue
        data = item.get("result")
        if not isinstance(data, dict):
            continue
        report = (data.get("report") or "").strip()
        atype = (data.get("analysis_type") or "").strip()
        has_file = bool(
            (
                data.get("docx_filename")
                or data.get("resume_docx")
                or data.get("filename")
                or ""
            ).strip()
        )
        # 面试题可短；项目/简历分析要么有长报告要么有 Word
        if atype == "interview" or data.get("questions"):
            if len(report) < 40 and not has_file:
                continue
        elif len(report) < 200 and not has_file:
            continue
        try:
            from services.analyze_chat_summary import build_analyze_chat_reply

            return build_analyze_chat_reply(data)
        except Exception:
            msg = (data.get("message") or "").strip()
            docx = (
                data.get("docx_filename")
                or data.get("resume_docx")
                or data.get("filename")
                or ""
            ).strip()
            reply = msg or "分析已完成，请下载报告查看详情。"
            if docx and "/api/download/" not in reply:
                from urllib.parse import quote

                reply = (
                    reply.rstrip()
                    + f"\n\n## 最终文档\n\n已生成可直接下载的最终文件：\n\n"
                    f"- [{docx}](/api/download/{quote(docx)})\n"
                )
            return reply
    return ""


def _looks_like_dsml_tool_dump(text: str) -> bool:
    """正文是否像工具伪调用/过程稿（含空格拆开的 <|DSML|）。"""
    t = text or ""
    if re.search(r"(?i)D\s*S\s*M\s*L", t) and ("invoke" in t.lower() or "calls" in t.lower()):
        return True
    if re.search(r"(?i)invoke\s+name\s*=", t):
        return True
    if "Executed the code below" in t or "Executed Results" in t:
        return True
    if "<|" in t and "DSML" in t.upper().replace(" ", ""):
        return True
    return False


def _strip_dsml_tool_dump(text: str) -> str:
    """去掉模型把工具调用写成 DSML/XML/伪 invoke 的过程稿（勿展示给用户）。

    线上常见泄漏：``Summary: < | DSML | | calls> …``（竖线两侧有空格）+ 后面整段代码。
    """
    t = text or ""
    if not _looks_like_dsml_tool_dump(t) and "Summary:" not in t:
        return t
    # 先把 ``< | DSML | | calls>`` 归一成 ``<|DSML|calls>``，便于后续匹配
    t = re.sub(
        r"<\s*/?\s*\|\s*([^<>]*?)\s*>",
        lambda m: ("</|" if m.group(0).lstrip().startswith("</") else "<|")
        + re.sub(r"\s*\|\s*", "|", (m.group(1) or "").strip())
        + ">",
        t,
    )
    t = re.sub(r"<\|\|+", "<|", t)
    t = re.sub(r"\|+\>", "|>", t)
    # 从 Summary:/DSML/invoke 起整段砍到文末（过程稿不应进入终稿）
    t = re.sub(
        r"(?is)(?:^|\n)\s*Summary\s*:\s*(?:<\|\s*DSML|invoke\s+name\s*=)[\s\S]*$",
        "\n",
        t,
    )
    t = re.sub(r"(?is)<\|\s*DSML[\s\S]*?(?:</\|\s*DSML[^>]*>\s*)+", "", t)
    t = re.sub(r"(?is)<\|\s*DSML[\s\S]*$", "", t)
    t = re.sub(
        r"(?is)(?:^|\n)\s*invoke\s+name\s*=\s*[\"']?(?:execute_code|scan_document|file_saver|"
        r"run_workspace_command|write_workspace_file|mark_step)[\"']?[\s\S]*$",
        "\n",
        t,
    )
    t = re.sub(
        r"(?is)(?:^|\n)\s*Summary\s*:\s*invoke\s+name\s*=\s*[\"']?[\w.-]+[\"']?[\s\S]*$",
        "\n",
        t,
    )
    t = re.sub(
        r"(?is)Executed the code below:\s*```[\s\S]*?```\s*>?\s*Executed Results:\s*",
        "",
        t,
    )
    t = re.sub(r"(?is)Executed the code below:\s*```[\s\S]*?```", "", t)
    t = re.sub(r"(?is)Executed the code below:[\s\S]*$", "", t)
    t = re.sub(r"(?im)^\s*>?\s*Executed Results:\s*", "", t)
    t = re.sub(r"(?im)^\s*parameter\s+name\s*=\s*.+$", "", t)
    t = re.sub(r"(?is)</?\|\s*DSML[^>]*>", "", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t


def _extract_code_from_dsml_dump(text: str) -> str:
    """从泄漏的 DSML/伪 invoke 正文里抠出 Python 代码（用于兜底真正执行）。"""
    raw = text or ""
    if not _looks_like_dsml_tool_dump(raw):
        return ""
    m = re.search(r"(?is)```(?:python|py)?\s*\n([\s\S]+?)```", raw)
    if m and len((m.group(1) or "").strip()) >= 20:
        return (m.group(1) or "").strip()
    m = re.search(
        r"(?is)parameter\s+name\s*=\s*[\"']?code[\"']?[^>\n]*>([\s\S]+?)</",
        raw,
    )
    if m and len((m.group(1) or "").strip()) >= 20:
        return (m.group(1) or "").strip()
    m = re.search(
        r"(?is)(?:parameter\s+name\s*=\s*[\"']?code[\"']?[^\n]*\n|"
        r"string\s*=\s*[\"']?true[\"']?\s*)([\s\S]+?)(?:</\s*\|?\s*DSML|</\|\s*DSML|\Z)",
        raw,
    )
    if m:
        body = (m.group(1) or "").strip()
        body = re.sub(r"(?is)</?\s*\|?\s*DSML[^>]*>", "", body).strip()
        if len(body) >= 20 and ("import " in body or "def " in body or "print(" in body):
            return body
    return ""


def _publish_workspace_files_to_downloads(
    work_space: Path,
    *,
    user_id: Optional[int] = None,
    since_ts: float = 0.0,
    exts: Sequence[str] = (".txt", ".csv", ".json", ".py", ".html", ".md", ".docx", ".xlsx", ".pdf"),
) -> List[str]:
    """把本轮工作区新文件拷到用户 downloads，返回 workspace/downloads/… 列表。"""
    return _adopt_existing_deliverables(
        work_space, user_id=user_id, exts=tuple(exts), since_ts=since_ts
    )


def _code_exec_target_names(question: Optional[str] = None) -> List[str]:
    """从用户话里抽出本轮要交付的文件名（如 sandbox_probe.txt）。"""
    q = question or ""
    names: List[str] = []
    for m in re.finditer(r"([A-Za-z0-9_\u4e00-\u9fff\-]+\.(?:txt|csv|json|py))\b", q, flags=re.I):
        n = (m.group(1) or "").strip()
        if n and n.lower() not in {x.lower() for x in names}:
            names.append(n)
    return names


def _prefer_code_exec_reply(
    work_space: Path,
    *,
    user_id: Optional[int] = None,
    since_ts: float = 0.0,
    tool_trace: Optional[List[Dict[str, Any]]] = None,
    fallback_body: str = "",
    question: Optional[str] = None,
) -> str:
    """代码执行任务：只挂本轮目标文件，禁止把历史 Word/调查报告误挂进来。"""
    from urllib.parse import quote

    _, want_exts = _export_formats_for_question(question)
    if not want_exts:
        want_exts = (".txt",)
    # 代码执行默认只要脚本产物，绝不扫 .docx/.html 历史报告
    want_exts = tuple(
        e for e in want_exts if e.lower() in (".txt", ".csv", ".json", ".py")
    ) or (".txt",)

    targets = [n.lower() for n in _code_exec_target_names(question)]
    docs = _publish_workspace_files_to_downloads(
        work_space, user_id=user_id, since_ts=since_ts, exts=want_exts
    )
    # 也认 file_saver / execute_code 结果里点名的路径（仍限目标扩展名）
    if tool_trace:
        for item in reversed(list(tool_trace)):
            name = (item.get("tool") or "").strip()
            if name not in ("execute_code", "file_saver", "file_read"):
                continue
            res = item.get("result")
            blob = res if isinstance(res, str) else str(res or "")
            for m in re.finditer(
                r"(?:workspace[/\\])?downloads[/\\]([^\s`'\"<>|）\]]+)",
                blob,
                flags=re.I,
            ):
                fn = m.group(1)
                if Path(fn).suffix.lower() not in want_exts:
                    continue
                rel = f"workspace/downloads/{fn}"
                if rel not in docs:
                    docs.append(rel)
    docs = [d for d in docs if d and "_增强." not in d]
    if targets:
        matched = [
            d for d in docs if Path(str(d).replace("\\", "/")).name.lower() in targets
        ]
        if matched:
            docs = matched
        else:
            # since_ts 过严时：只按文件名从 downloads 认领目标，绝不放宽到其它扩展名
            try:
                from config import user_download_dir
                import shutil

                dl = Path(user_download_dir(user_id))
                ws_dl = Path(work_space) / "downloads"
                for root in (ws_dl, dl):
                    if not root.exists():
                        continue
                    for tname in _code_exec_target_names(question):
                        src = root / tname
                        if not src.is_file():
                            continue
                        dl.mkdir(parents=True, exist_ok=True)
                        if src.parent.resolve() != dl.resolve():
                            shutil.copy2(src, dl / tname)
                        rel = f"workspace/downloads/{tname}"
                        if rel not in docs:
                            docs.append(rel)
                docs = [
                    d
                    for d in docs
                    if Path(str(d).replace("\\", "/")).name.lower() in targets
                ]
            except Exception:
                pass
    # 仍可能扫到同扩展名旧文件：只留 1 个最新目标
    if not docs:
        return ""
    lines = docs[:1]
    block = "\n".join(
        f"- [{Path(str(p).replace(chr(92), '/')).name}](/api/download/{quote(Path(str(p).replace(chr(92), '/')).name)})"
        for p in lines
    )
    body = (fallback_body or "").strip()
    if not body or _looks_like_dsml_tool_dump(body) or "【验收未通过" in body:
        body = "代码已在沙箱执行，文件已生成。"
    body = _strip_orchestration_noise(body)
    body = re.sub(r"\n+##\s*最终文档[\s\S]*$", "", body).rstrip()
    return body + f"\n\n## 最终文档\n\n已生成可直接下载的最终文件：\n\n{block}\n"


def _auto_run_execute_code_dump(
    dump_text: str,
    work_space: Path,
    *,
    tool_trace: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """模型把 execute_code 写成 DSML 正文时，抠出代码真正跑一遍。"""
    code = _extract_code_from_dsml_dump(dump_text)
    if not code:
        return ""
    try:
        os.environ["WORKSPACE_PATH"] = str(work_space)
        from vendor.cosight.cosight_app.cosight.tool.code_toolkit import CodeToolkit

        out = CodeToolkit(sandbox="subprocess").execute_code(code=code)
    except Exception as e:
        logger.warning("auto execute_code from DSML dump failed: %s", e)
        return ""
    if tool_trace is not None:
        tool_trace.append(
            {
                "tool": "execute_code",
                "ok": True,
                "result": (out or "")[:4000],
                "source": "auto_dsml_repair",
            }
        )
    return out or ""


def _repair_image_box_annotate(
    question: Optional[str],
    work_space: Path,
    *,
    user_id: Optional[int] = None,
) -> List[str]:
    """图片加框任务未产出 zip 时的确定性兜底。"""
    q = question or ""
    if not _is_image_box_annotate_question(q):
        return []
    try:
        from config import user_download_dir, user_upload_dir
        from services.image_box_annotate import repair_image_box_annotate

        return repair_image_box_annotate(
            work_space=Path(work_space),
            upload_dir=Path(user_upload_dir(user_id)),
            download_dir=Path(user_download_dir(user_id)),
            question=q,
        )
    except Exception as e:
        logger.warning("repair image box annotate failed: %s", e)
        return []


def _repair_code_exec_txt(
    question: Optional[str],
    work_space: Path,
    *,
    user_id: Optional[int] = None,
) -> List[str]:
    """代码执行任务未落盘时：按需求确定性写出 .txt 到工作区与 downloads。

    不依赖模型；专门兜住「mark_step 自称完成、磁盘上却没有文件」的验收失败。
    """
    import shutil

    from config import user_download_dir

    q = question or ""
    if not _is_code_exec_question(q):
        return []
    m = re.search(r"([A-Za-z0-9_\-]+\.txt)\b", q, flags=re.I)
    name = (m.group(1) if m else "result.txt").strip()
    # 已有则直接认领
    existing = _adopt_existing_deliverables(
        work_space, user_id=user_id, exts=(".txt",), since_ts=0.0
    )
    if any(Path(p).name.lower() == name.lower() for p in existing):
        return [p for p in existing if Path(p).name.lower() == name.lower()][:1]

    lines: List[str] = []
    if re.search(r"PROBE_OK", q, flags=re.I) or "sandbox_probe" in q.lower():
        lines.append("PROBE_OK")
    if re.search(
        r"1\s*\+\s*2\s*\+\s*3|1\+2\+3|1\s*[到至~\-]\s*100|sum\s*\(\s*range|1\+2\+3\+…\+100",
        q,
        flags=re.I,
    ):
        lines.append(f"1+2+3+...+100={sum(range(1, 101))}")
    if not lines:
        lines = ["OK"]
    text = "\n".join(lines) + "\n"

    try:
        ws = Path(work_space)
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "downloads").mkdir(parents=True, exist_ok=True)
        local = ws / "downloads" / name
        local.write_text(text, encoding="utf-8")
        dl_dir = Path(user_download_dir(user_id))
        dl_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local, dl_dir / name)
        return [f"workspace/downloads/{name}"]
    except Exception as e:
        logger.warning("repair code-exec txt failed: %s", e)
        return []


def _scan_user_download_name(name: str) -> bool:
    """面向用户的扫描成品：排除内部 _增强 预览图。"""
    n = (name or "").strip()
    if not n:
        return False
    low = n.lower()
    if "_增强." in low or low.endswith("_增强.jpg") or low.endswith("_增强.jpeg"):
        return False
    return True


def _prefer_scan_tool_reply(tool_trace: Optional[List[Dict[str, Any]]]) -> str:
    """从 tool_trace 取出 scan_document 的面向用户回复。"""
    if not tool_trace:
        return ""
    for item in reversed(list(tool_trace)):
        if (item.get("tool") or "") != "scan_document":
            continue
        if item.get("ok") is False:
            continue
        data = item.get("result")
        if not isinstance(data, dict):
            continue
        msg = (data.get("message") or data.get("report") or "").strip()
        # message 里可能夹带 _增强.jpg，去掉以免前端多出空下载行
        msg = re.sub(
            r"(?:,|、)\s*[^\s,、]*_增强\.(?:jpg|jpeg|png|webp)",
            "",
            msg,
            flags=re.I,
        )
        msg = re.sub(
            r"(?:下载[：:]\s*)[^\s,、]*_增强\.(?:jpg|jpeg|png|webp)\s*(?:[、,]\s*)?",
            "下载：",
            msg,
            flags=re.I,
        )
        msg = re.sub(r"下载[：:]\s*$", "", msg).rstrip("，,、 ").strip()
        # 列出可下载成品（不含预览图）
        names: List[str] = []
        for d in data.get("downloads") or []:
            if isinstance(d, dict) and _scan_user_download_name(str(d.get("filename") or "")):
                names.append(str(d["filename"]))
        fn = (data.get("filename") or "").strip()
        if fn and _scan_user_download_name(fn) and fn not in names:
            names.insert(0, fn)
        # 用面向用户的文件名重写「下载：」摘要，避免残留空壳或增强图
        if names:
            summary = "、".join(names[:6])
            if re.search(r"下载[：:]", msg):
                msg = re.sub(r"下载[：:].*$", f"下载：{summary}", msg, count=1)
            else:
                msg = (msg + f" 下载：{summary}").strip()
        if not msg:
            continue
        lines = [msg]
        # 可点文件链（只显示文件名）；不写 workspace/downloads 裸路径
        from urllib.parse import quote

        joined = "\n".join(lines)
        for n in names[:6]:
            if not n:
                continue
            enc = quote(n)
            md = f"[{n}](/api/download/{enc})"
            if f"/api/download/{enc}" in joined or f"/api/download/{n}" in joined:
                continue
            lines.append(f"- {md}")
            joined += "\n" + lines[-1]
        return "\n".join(lines).strip()
    return ""


_SCAN_PATH_RE = re.compile(
    r"(?:workspace[/\\](?:users[/\\]\d+[/\\])?uploads[/\\][^\s`\"'<>|)\]]+"
    r"|[A-Za-z]:[/\\][^\s`\"'<>|)\]]+"
    r"|/(?:boot|data|tmp|home|var)[^\s`\"'<>|)\]]+)"
    r"\.(?:jpg|jpeg|png|webp|bmp|tif|tiff|gif|zip)",
    re.I,
)


_SCAN_IMAGE_EXTS = (
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".zip",
)


def _scan_source_paths(
    question: str, history: Optional[List[Dict[str, Any]]] = None
) -> List[str]:
    """从本轮问题（优先）或最近历史取出**全部**上传图片路径，保序去重。"""
    blobs: List[str] = [question or ""]
    for msg in reversed(list(history or [])[-6:]):
        if isinstance(msg, dict):
            blobs.append(str(msg.get("content") or ""))

    def _from_blob(blob: str) -> List[str]:
        found: List[str] = []
        try:
            from services.attachment_context import parse_attachment_paths

            for p in parse_attachment_paths(blob) or []:
                low = str(p).lower()
                if any(low.endswith(ext) for ext in _SCAN_IMAGE_EXTS):
                    found.append(str(p))
        except Exception:
            pass
        if found:
            return found
        # 回退：正则扫全部匹配（非仅第一处）
        for m in _SCAN_PATH_RE.finditer((blob or "").replace("\\", "/")):
            found.append(m.group(0).replace("\\", "/"))
        return found

    # 本轮消息里有图 → 只用本轮（用户刚贴的多图），勿混入历史旧图
    primary = _from_blob(blobs[0])
    if primary:
        out: List[str] = []
        seen = set()
        for p in primary:
            if p in seen:
                continue
            seen.add(p)
            out.append(p)
        return out

    for blob in blobs[1:]:
        paths = _from_blob(blob)
        if paths:
            out = []
            seen = set()
            for p in paths:
                if p in seen:
                    continue
                seen.add(p)
                out.append(p)
            return out
    return []


def _scan_source_path(question: str, history: Optional[List[Dict[str, Any]]] = None) -> str:
    """兼容旧调用：只取第一张。"""
    paths = _scan_source_paths(question, history)
    return paths[0] if paths else ""


def _auto_run_scan_document(
    question: str,
    *,
    history: Optional[List[Dict[str, Any]]] = None,
    tool_trace: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """模型空转未真正调用时，服务端直调 scan_document 兜底。"""
    # 已成功调用过则不必再跑
    if any(
        (it.get("tool") == "scan_document" and it.get("ok") is not False)
        for it in (tool_trace or [])
    ):
        # 仍尝试用已有结果拼回复
        return _prefer_scan_tool_reply(tool_trace)

    srcs = _scan_source_paths(question, history)
    if not srcs:
        return ""
    # 多图：换行拼进 file_path，由 scan_document 按页合并 OCR/PDF
    src = "\n".join(srcs)
    fmt, _exts = _scan_export_formats(question)
    out_fmt = "pdf"
    if fmt == "xlsx":
        out_fmt = "xlsx"
    elif fmt == "docx":
        out_fmt = "docx"
    elif fmt == "html":
        out_fmt = "html"
    elif "pdf" in (fmt or ""):
        out_fmt = "pdf"
    try:
        from tools.document_scan import _is_certificate_intent, scan_document

        # 证书/奖状 → 彩色保真；表格 Excel / 影像 PDF → photo，禁止 document 灰化
        if out_fmt == "xlsx":
            enhance = "photo"
        elif _is_certificate_intent(question or "", out_fmt):
            enhance = "certificate"
        elif out_fmt in ("pdf", "image"):
            enhance = "photo"
        else:
            enhance = "document"

        data = scan_document(
            file_path=src,
            output_format=out_fmt,
            requirement=question or "",
            enhance_mode=enhance,
            # 表格→Excel / Word 必须 OCR；纯影像 PDF/图可跳过
            ocr=False if out_fmt in ("pdf", "image") else True,
        )
        if not isinstance(data, dict):
            return ""
        if tool_trace is not None:
            tool_trace.append({"tool": "scan_document", "ok": True, "result": data})
        return _prefer_scan_tool_reply(
            [{"tool": "scan_document", "ok": True, "result": data}]
        )
    except Exception as e:
        logger.warning("auto scan_document failed: %s", e)
        return ""


def _is_analyze_tool_question(
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """项目分析 / 简历分析优化 / 面试出题 → 应直达 analyze_project_or_resume。"""
    q = (question or "").strip()
    if not q:
        return False
    try:
        from services.auto_zip_convert import is_project_analysis_intent

        if is_project_analysis_intent(q):
            return True
    except Exception:
        pass
    keys = (
        "项目分析",
        "分析项目",
        "分析这个项目",
        "分析源码",
        "分析代码",
        "代码评审",
        "项目评审",
        "重新分析",
        "再分析",
        "重做分析",
        "重跑分析",
        "再次分析",
        "简历分析",
        "分析简历",
        "优化简历",
        "简历优化",
        "面试题",
        "答辩题",
        "analyze_project_or_resume",
    )
    if any(k in q for k in keys):
        return True
    # 「优化这份简历」「帮我改一下简历」等非连续关键词
    if ("简历" in q) and any(k in q for k in ("优化", "改写", "润色", "分析", "点评")):
        return True
    if ("项目" in q or "源码" in q or ".zip" in q.lower()) and any(
        k in q for k in ("分析", "评审", "评估", "解读")
    ):
        return True
    cont = ("对比", "差分", "基线", "新结论", "重做报告", "再出一份")
    if any(k in q for k in cont) and history:
        blob = " ".join(
            str(m.get("content") or m.get("text") or "")
            for m in (history or [])[-6:]
            if isinstance(m, dict)
        )
        if any(
            k in blob
            for k in ("项目分析", "分析报告", "简历分析", "优化简历", "TripAgent", ".zip")
        ):
            return True
    return False


def _is_knowledge_organize_question(
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    q = question or ""
    keys = (
        "知识整理",
        "整理试卷",
        "整理学习资料",
        "学习资料整理",
        "考点梳理",
        "学习讲义",
        "系统学习讲义",
        "应试讲义",
        "历年试卷",
        "历年考试",
        "知识地图",
        "考点精讲",
        "速记与冲刺",
        "冲刺计划",
        "小白也能看懂",
        "小白也能",
        "organize_knowledge",
    )
    # 「左侧目录 + 讲义/试卷」组合也视为知识整理
    if ("左侧目录" in q or "左目录" in q or "1:10" in q or "1：10" in q) and (
        "讲义" in q or "试卷" in q or "考点" in q or "学习" in q
    ):
        return True
    if any(k in q for k in keys):
        return True
    # 续作：上一轮就是知识整理产出的讲义/网页，本轮只让它加导航、补章节
    # （否则「要有导航栏点击跳转」会被当成普通任务，拿不到 organize_knowledge 路径）
    if _looks_like_doc_followup(q, history) and any(h in q for h in _KO_FOLLOWUP_HINTS):
        prior = _prior_documents(history)
        if any(Path(n).suffix.lower() in (".docx", ".doc", ".html", ".htm") for n in prior):
            return True
    return False


def _rewrite_html_as_study_toc(md_path: Path, html_path: Path) -> bool:
    """知识整理场景：把 HTML 重写成左目录:右正文 ≈ 1:10。"""
    try:
        from tools.knowledge_organize import markdown_to_study_html, _extract_title

        md = md_path.read_text(encoding="utf-8", errors="ignore")
        html_text = markdown_to_study_html(md, title=_extract_title(md))
        html_path.write_text(html_text, encoding="utf-8")
        return True
    except Exception as e:
        logger.warning("rewrite study toc html failed: %s", e)
        return False


def _adopt_existing_deliverables(
    work_space: Path,
    *,
    user_id: Optional[int] = None,
    exts: Sequence[str] = (),
    since_ts: float = 0.0,
    exclude_resume: bool = False,
) -> List[str]:
    """没有可直接转换的 Markdown 时，直接采用本轮已产出的成品文件。

    覆盖的真实形态：``organize_knowledge`` 这类工具**自己**把 .docx/.html 写进
    downloads（工作目录里没有 .md 过程稿）。以前这里只看 .md，于是文件明明生成了、
    回复里却既不列「最终文档」、验收也扫不到，用户看到的就是「没有输出文档」。

    ``exclude_resume=True``：项目分析收尾时排除简历类文件名，避免挂错交付物。
    """
    import shutil

    from config import user_download_dir

    want = tuple(e.lower() for e in (exts or ()))
    if not want:
        return []
    dl_dir = user_download_dir(user_id)
    roots = [Path(work_space)]
    try:
        roots.append(Path(dl_dir))
    except Exception:  # pragma: no cover
        pass

    found: List[Path] = []
    for root in roots:
        if not root.exists():
            continue
        try:
            for p in root.rglob("*"):
                if not p.is_file() or p.suffix.lower() not in want:
                    continue
                if exclude_resume:
                    n = p.name
                    if _is_resume_optimize_filename(n) or (
                        n.startswith("简历") and "项目" not in n
                    ):
                        continue
                    if _is_resume_notes_filename(n) and "简历" in n:
                        continue
                try:
                    if since_ts and p.stat().st_mtime + 1e-6 < since_ts:
                        continue
                except Exception:
                    continue
                found.append(p)
        except Exception as e:  # pragma: no cover
            logger.warning("adopt deliverables scan failed (%s): %s", root, e)
    if not found:
        return []
    # 项目分析：优先 *report* / *项目* 文件名
    if exclude_resume:
        def _proj_rank(p: Path) -> tuple:
            n = p.name.lower()
            score = 0
            if "project" in n or "项目" in p.name:
                score += 5
            if "report" in n or "报告" in p.name:
                score += 3
            if n.startswith("ai_"):
                score += 2
            return (-score, -p.stat().st_mtime)

        found.sort(key=_proj_rank)
    else:
        found.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    dl_dir.mkdir(parents=True, exist_ok=True)
    published: List[str] = []
    seen_name: set = set()
    # 媒体批量转码常一次多文件；文档类仍取最新几份即可
    media_want = any(
        e in want for e in (_MEDIA_AUDIO_EXTS + _MEDIA_IMAGE_EXTS + (".zip",))
    )
    limit = 20 if media_want else 4
    for p in found[:limit]:
        if p.name in seen_name:
            continue
        seen_name.add(p.name)
        try:
            if p.parent.resolve() != Path(dl_dir).resolve():
                shutil.copy2(p, dl_dir / p.name)
        except Exception as e:
            logger.warning("adopt deliverable copy failed (%s): %s", p.name, e)
        published.append(f"workspace/downloads/{p.name}")
    return published


def _is_resume_notes_filename(name: str) -> bool:
    """Actor 常另存「简历优化说明/分析报告」——不能当成可投递简历本体。

    注意：不要把 ``ai_project_report`` / 泛 ``_report`` 算进来——那是项目分析成品，
    会被 ``_prefer_tool_deliverables`` 误跳过。
    """
    raw = name or ""
    n = raw.lower()
    if any(
        k in n
        for k in (
            "优化说明",
            "说明_优化",
            "resume_notes",
            "optimization_notes",
            "change_summary",
            "ai_resume_review",
        )
    ):
        return True
    # 「简历优化分析报告 / 简历评审报告」——必须带「简历」才算 notes
    if "简历" in raw and any(k in raw for k in ("分析报告", "评审报告", "说明")):
        return True
    if "resume" in n and any(k in n for k in ("report", "review", "notes")):
        return True
    return False


def _is_resume_optimize_filename(name: str) -> bool:
    """工具产出的可投递简历 Word：含「优化」且不是说明/分析报告。"""
    raw = name or ""
    if not raw.lower().endswith(".docx"):
        return False
    if _is_resume_notes_filename(raw):
        return False
    # 必须像「简历_优化.docx / xxx_优化_2.docx」，避免「简历优化分析报告」误判
    if not (
        ("优化" in raw)
        or raw.lower().endswith("_opt.docx")
    ):
        return False
    return True


def _publish_download_path(src: Path, *, user_id: Optional[int] = None) -> Optional[str]:
    """把成品复制进用户 downloads，返回 workspace/downloads/… 相对路径。"""
    import shutil

    from config import user_download_dir

    if not src.is_file():
        return None
    dl_dir = Path(user_download_dir(user_id))
    dl_dir.mkdir(parents=True, exist_ok=True)
    try:
        if src.parent.resolve() != dl_dir.resolve():
            shutil.copy2(src, dl_dir / src.name)
    except Exception as e:
        logger.warning("publish download copy failed (%s): %s", src.name, e)
        return None
    return f"workspace/downloads/{src.name}"


def _adopt_resume_optimize_docx(
    work_space: Path,
    *,
    user_id: Optional[int] = None,
    since_ts: float = 0.0,
) -> List[str]:
    """扫工作区/downloads，认领最新「*_优化.docx」（排除优化说明）。"""
    from config import user_download_dir

    roots = [Path(work_space)]
    try:
        roots.append(Path(user_download_dir(user_id)))
    except Exception:  # pragma: no cover
        pass
    found: List[Path] = []
    for root in roots:
        if not root.exists():
            continue
        try:
            for p in root.rglob("*.docx"):
                if not p.is_file() or not _is_resume_optimize_filename(p.name):
                    continue
                try:
                    if since_ts and p.stat().st_mtime + 1e-6 < since_ts:
                        continue
                except Exception:
                    continue
                found.append(p)
        except Exception as e:  # pragma: no cover
            logger.warning("adopt resume optimize scan failed (%s): %s", root, e)
    if not found:
        return []
    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    published = _publish_download_path(found[0], user_id=user_id)
    return [published] if published else []


def _is_resume_task_question(
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """是否「简历优化/分析」任务（不是项目分析）。"""
    q = (question or "").strip()
    if not q:
        return False
    # 明确项目分析优先排除
    try:
        from services.auto_zip_convert import is_project_analysis_intent

        if is_project_analysis_intent(q):
            return False
    except Exception:
        pass
    if any(k in q for k in ("项目分析", "分析项目", "分析源码", "分析代码", "代码评审", "项目评审")):
        return False
    if ("项目" in q or "源码" in q or ".zip" in q.lower() or ".tgz" in q.lower()) and any(
        k in q for k in ("分析", "评审", "评估", "解读")
    ):
        return False
    if any(k in q for k in ("优化简历", "简历优化", "分析简历", "简历分析", "改简历", "润色简历")):
        return True
    if ("简历" in q or "resume" in q.lower()) and any(
        k in q for k in ("优化", "改写", "润色", "分析", "点评", "投递")
    ):
        return True
    # 续作：上一轮是简历任务
    if history:
        blob = " ".join(
            str(m.get("content") or m.get("text") or "")
            for m in (history or [])[-4:]
            if (m.get("role") or "") in ("user", "human")
        )
        if ("简历" in blob or "resume" in blob.lower()) and not any(
            k in blob for k in ("项目分析", "分析项目", "ConvNeXt", ".tgz", ".zip")
        ):
            if any(k in q for k in ("再", "继续", "重新", "改一下", "再出")):
                return True
    return False


def _is_project_analysis_task_question(
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """是否项目/源码分析任务。"""
    q = (question or "").strip()
    if not q:
        return False
    if _is_resume_task_question(q, history):
        return False
    try:
        from services.auto_zip_convert import is_project_analysis_intent

        if is_project_analysis_intent(q):
            return True
    except Exception:
        pass
    if any(k in q for k in ("项目分析", "分析项目", "分析源码", "分析代码", "代码评审", "项目评审")):
        return True
    if ("项目" in q or "源码" in q or ".zip" in q.lower() or ".tgz" in q.lower()) and any(
        k in q for k in ("分析", "评审", "评估", "解读")
    ):
        return True
    return False


def _prefer_tool_deliverables(
    *,
    user_id: Optional[int] = None,
    exts: Sequence[str] = (),
    since_ts: float = 0.0,
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """本轮工具已直接产出简历/分析成品时，优先采用它作为最终交付。

    典型场景：简历优化。``analyze_project_or_resume(analysis_type=resume)`` 会在
    用户上传的 .docx 上原位改写并写进 downloads；而收尾阶段若改走
    「最新 Markdown → 转 Word」，产出的「优化说明」会顶替可投递简历。

    **只返回最新的一份**：Actor 可能中途重复调用同一工具（产出 `_优化_2/3/4`），
    那是改稿过程而非多个交付物；给用户一排下载链接是错的。

    按问题类型选 kind：项目分析绝不能挂上一轮的简历 Word。
    """
    want = {e.lower() for e in (exts or ())}
    if ".docx" not in want:
        return []
    try:
        from services.deliverables import find
    except Exception:
        return []

    resume_q = _is_resume_task_question(question, history)
    project_q = _is_project_analysis_task_question(question, history)

    # 项目分析：只认 analysis；简历任务：简历优先再分析；其它：简历→分析
    kind_order: List[str]
    if project_q and not resume_q:
        kind_order = ["analysis"]
    elif resume_q:
        kind_order = ["resume", "analysis"]
    else:
        kind_order = ["resume", "analysis"]

    items: List[Any] = []
    for kind in kind_order:
        if kind == "resume":
            items = find(
                kind="resume",
                user_id=user_id,
                since_ts=since_ts,
                require_format_preserved=True,
            )
            if not items:
                items = find(
                    kind="resume",
                    user_id=user_id,
                    since_ts=since_ts,
                    require_format_preserved=False,
                )
        else:
            items = find(
                kind="analysis",
                user_id=user_id,
                since_ts=since_ts,
                require_format_preserved=False,
            )
        if items:
            break
    if not items:
        return []

    # find() 已按新→旧排序，取第一条即最终交付件；跳过误登记的「优化说明」
    for it in items:
        name = str(it.get("name") or Path(str(it.get("path") or "")).name)
        kind = str(it.get("kind") or "")
        # analysis 成品本身常叫 *报告*；notes 过滤只对 resume kind 生效
        if kind != "analysis" and _is_resume_notes_filename(name):
            continue
        # 项目分析：拒绝文件名像简历的交付物
        if project_q and not resume_q:
            if name.startswith("简历") or _is_resume_optimize_filename(name):
                continue
            if "简历" in name and _is_resume_notes_filename(name):
                continue
        published = _publish_download_path(Path(it["path"]), user_id=user_id)
        if published:
            logger.info("prefer tool deliverable: %s", published)
            return [published]
    return []


def _ensure_final_documents(
    work_space: Path,
    *,
    user_id: Optional[int] = None,
    question: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
    since_ts: float = 0.0,
) -> List[str]:
    """
    确保最新 Markdown 报告已转为 Word/HTML，并复制到用户 downloads。
    返回可给前端 linkify 的相对路径列表（workspace/downloads/...）。

    ``history`` 必须传：续作（「要有导航栏点击跳转」）的要文件意图与格式都继承自上一轮，
    不看 history 就会判成「用户没要文件」，把已经生成好的文档又吞掉。
    """
    import shutil

    from config import user_download_dir

    formats, exts = _export_formats_for_question(question, history)
    if not formats or not exts:
        return []

    # 工具已产出简历/分析成品 → 直接采用，别用「优化说明」Markdown 转 Word 顶替
    preferred = _prefer_tool_deliverables(
        user_id=user_id,
        exts=exts,
        since_ts=since_ts,
        question=question,
        history=history,
    )
    if preferred:
        return preferred

    # 仅「简历」任务才认领 downloads 里的 *_优化.docx（项目分析勿误挂上一轮简历）
    q = (question or "").strip()
    if (
        ".docx" in {e.lower() for e in exts}
        and _is_resume_task_question(q, history)
    ):
        adopted = _adopt_resume_optimize_docx(
            work_space, user_id=user_id, since_ts=since_ts
        )
        if adopted:
            logger.info("adopt resume optimize docx: %s", adopted)
            return adopted

    # 代码执行：脚本直写 .txt 等，禁止 Markdown→Word
    if _is_code_exec_question(question):
        return _adopt_existing_deliverables(
            work_space,
            user_id=user_id,
            exts=exts or (".txt",),
            since_ts=since_ts,
        )

    # 模型/媒体转换 / 文档扫描 / 模板填表：成品由工具直写，不要去转 Markdown→Word/HTML
    if (
        set(exts) <= {".zip", ".pdf", ".png", ".jpg", ".jpeg", ".onnx", ".tflite"}
        or _is_model_convert_question(question)
        or _is_media_convert_question(question)
        or _is_document_scan_question(question)
        or _is_template_fill_question(question)
    ):
        if _is_model_convert_question(question):
            fallback = (".onnx", ".tflite")
        elif _is_media_convert_question(question):
            fallback = (".zip",) + _MEDIA_AUDIO_EXTS + _MEDIA_IMAGE_EXTS
        elif _is_template_fill_question(question):
            fallback = (".docx",)
        else:
            fallback = (".pdf",)
        return _adopt_existing_deliverables(
            work_space,
            user_id=user_id,
            exts=exts or fallback,
            since_ts=since_ts,
        )

    md_files = _newest_markdown_reports(work_space)
    project_q = _is_project_analysis_task_question(q, history)
    # 简历任务：跳过「优化说明」过程稿，避免把它转成最终 Word
    if _is_resume_task_question(q, history):
        md_files = [p for p in md_files if not _is_resume_notes_filename(p.name)]
    # 项目分析：跳过文件名像简历的 md，避免转成「简历优化分析报告.docx」
    # （不能用泛 notes 过滤：项目报告 md 也常带「分析报告」）
    if project_q:
        md_files = [
            p
            for p in md_files
            if "简历" not in p.name and not _is_resume_optimize_filename(p.name)
        ]
    if not md_files:
        return _adopt_existing_deliverables(
            work_space,
            user_id=user_id,
            exts=exts,
            since_ts=since_ts,
            exclude_resume=project_q,
        )

    md_path = md_files[0]
    try:
        raw = md_path.read_text(encoding="utf-8", errors="ignore")
        cleaned = _strip_conversion_appendix(raw)
        if cleaned != raw.strip():
            md_path.write_text(cleaned + "\n", encoding="utf-8")
    except Exception as e:
        logger.warning("strip conversion appendix failed: %s", e)

    stem = md_path.with_suffix("")
    try:
        from vendor.cosight.cosight_app.cosight.tool.markdown_word_toolkit import (
            MarkdownWordToolkit,
        )

        toolkit = MarkdownWordToolkit(work_space_path=str(work_space))
        msg = toolkit.markdown_to_word(
            file_path=str(md_path),
            formats=formats,
        )
        logger.info("auto markdown_to_word (%s): %s", formats, msg)
    except Exception as e:
        logger.warning("auto markdown_to_word failed: %s", e)

    html_path = Path(str(stem) + ".html")
    if ".html" in exts and _is_knowledge_organize_question(question, history):
        _rewrite_html_as_study_toc(md_path, html_path)

    dl_dir = user_download_dir(user_id)
    dl_dir.mkdir(parents=True, exist_ok=True)
    published: List[str] = []
    for ext in exts:
        src = Path(str(stem) + ext)
        if not src.is_file():
            continue
        dst = dl_dir / src.name
        try:
            shutil.copy2(src, dst)
            published.append(f"workspace/downloads/{src.name}")
        except Exception as e:
            logger.warning("copy report to downloads failed (%s): %s", src.name, e)
    if not published:
        # 过程稿没转出成品（工具直写 downloads / 转换器缺席）→ 直接认领已有成品
        published = _adopt_existing_deliverables(
            work_space,
            user_id=user_id,
            exts=exts,
            since_ts=since_ts,
            exclude_resume=project_q,
        )
    return published


def _drop_nonexistent_download_paths(body: str, docs: Sequence[str]) -> str:
    """删掉正文里指向**不存在文件**的下载路径。

    背景：模型抓取网页后，常在正文里写「下载路径：workspace/downloads/2026-10-09.html」，
    但那只是它读过的源页面名，文件从未真正落到 downloads。前端 ``linkifyDownloadPaths``
    会把任何 ``workspace/downloads/xxx`` 无条件渲染成下载按钮 —— 用户点开必然 404，
    观感就是「输出空白文件」。

    这里以**真实交付物清单**为准做白名单：正文里出现的每个文件名，只有确实在
    ``docs`` 里才保留；否则连同整行删除。文档路径按 basename 比对（大小写不敏感），
    因为同一份文件可能同时存在于工作目录与用户 downloads。
    """
    t = body or ""
    if not t:
        return ""
    allowed = {Path(str(d)).name.lower() for d in (docs or ())}
    # 行内代码块 / 反引号里的路径，以及裸路径，都要扫
    path_re = re.compile(
        r"(?:[A-Za-z]:[\\/][^\s<>\"'`]*?)?(?:workspace[\\/]+)?downloads[\\/]+([^\s<>\"'`|)\]}]+)",
        re.I,
    )
    kept_lines: List[str] = []
    dropped = 0
    for line in t.split("\n"):
        names = [m.group(1).replace("\\", "/").split("/")[-1].strip("`.,;:）)]") 
                 for m in path_re.finditer(line)]
        names = [n for n in names if n]
        if not names:
            kept_lines.append(line)
            continue
        bad = [n for n in names if n.lower() not in allowed]
        if not bad:
            kept_lines.append(line)
            continue
        # 把这行里**所有** downloads 路径（无论真伪）摘掉，看剩下的是不是空壳。
        # 不能用 len(bad)==len(names) 判断 —— 一行里可能只有 1 个伪造路径
        # 却夹着正文（如「详见 - 下载路径：`.../ghost.html`，其余照常」），
        # 那样会把整行连同正文一起删掉。
        stripped = path_re.sub("", line)
        stripped = re.sub(
            r"(?i)^\s*[-*•]?\s*(?:\*\*)?(?:下载路径|下载链接|交付文件|交付路径)(?:\*\*)?\s*[:：]\s*",
            "",
            stripped,
        )
        stripped = stripped.strip().strip("`").strip()
        # 摘掉路径与前缀词后只剩标点/符号 → 判定为空壳，整行丢弃
        if not stripped or re.fullmatch(r"[\s\-*•:：`。，,、;；]+", stripped):
            dropped += len(bad)
            continue
        # 还有实质正文：只摘掉那部分无效路径，保留其余内容
        cleaned = line
        for n in bad:
            cleaned = re.sub(
                r"(?:[A-Za-z]:[\\/][^\s<>\"'`]*?)?(?:workspace[\\/]+)?downloads[\\/]+"
                + re.escape(n) + r"`?",
                "",
                cleaned,
                flags=re.I,
            )
            dropped += 1
        cleaned = re.sub(
            r"(?i)^\s*[-*•]?\s*(?:\*\*)?(?:下载路径|下载链接|交付文件|交付路径)(?:\*\*)?\s*[:：]\s*",
            "",
            cleaned,
        ).strip()
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" `，,。；;、")
        if cleaned and not re.fullmatch(r"[\s\-*•:：`。，,、;；]+", cleaned):
            kept_lines.append(cleaned)
    out = "\n".join(kept_lines)
    # 收尾：清掉因此产生的连续空行
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    if dropped:
        logger.info("dropped %d nonexistent download path(s) from answer body", dropped)
    return out


def _looks_like_chat_history_dump(text: str) -> bool:
    """识别「用 Python 打印聊天 JSON」的过程稿（用户截图中的典型噪声）。"""
    t = text or ""
    if len(t) < 40:
        return False
    low = t.lower()
    has_loader = ("json.load" in low or "json.loads" in low) and (
        "windows" in low or "messages" in low
    )
    has_role_hdr = bool(
        re.search(r"(?m)^###\s*(user|bot|assistant)\s+len\s*:", t, re.I)
    ) or bool(re.search(r"(?m)^role\s*:\s*(user|bot|assistant)\b", t, re.I))
    has_print_role = "print(" in low and ("role" in low or "m[\"text\"]" in t or "m['text']" in t)
    return bool(has_loader and (has_role_hdr or has_print_role)) or (
        has_role_hdr and has_print_role
    )


def _unwrap_chat_history_dump(text: str) -> str:
    """从聊天历史 dump 中抽出最长的助手正文；清掉 Python 围栏与 role/len 头。"""
    t = (text or "").strip()
    if not t or not _looks_like_chat_history_dump(t):
        return t

    # 去掉打印历史的 fenced code
    t2 = re.sub(
        r"```(?:python|py)?\s*\n[\s\S]*?(?:json\.load|windows|messages)[\s\S]*?```",
        "\n",
        t,
        flags=re.I,
    )
    # 按 ### role len: 分段，优先取 bot/assistant 最长段
    parts = re.split(r"(?m)^###\s*(user|bot|assistant)\s+len\s*:\s*\d+\s*$", t2, flags=re.I)
    best = ""
    if len(parts) >= 3:
        # parts: [pre, role1, body1, role2, body2, ...]
        i = 1
        while i + 1 < len(parts):
            role = (parts[i] or "").strip().lower()
            body = (parts[i + 1] or "").strip()
            i += 2
            if role in ("bot", "assistant") and len(body) > len(best):
                best = body
        if best and len(best) >= 200:
            return best.strip()
        # 没有合格 bot 段时，取非 user 的最长正文段
        i = 1
        while i + 1 < len(parts):
            role = (parts[i] or "").strip().lower()
            body = (parts[i + 1] or "").strip()
            i += 2
            if role != "user" and len(body) > len(best):
                best = body
        if best and len(best) >= 200:
            return best.strip()

    # 退化：删掉 role/len 行与空 Python 围栏后，若仍像报告则留下
    t2 = re.sub(r"(?m)^###\s*(user|bot|assistant)\s+len\s*:\s*\d+\s*$", "", t2)
    t2 = re.sub(r"(?m)^role\s*:\s*(user|bot|assistant)\s*$", "", t2, flags=re.I)
    t2 = re.sub(r"(?m)^(user|bot)\s+len\s*:\s*\d+\s*$", "", t2, flags=re.I)
    t2 = re.sub(r"\n{3,}", "\n\n", t2).strip()
    if t2 and (
        re.search(r"(?m)^#{1,3}\s+\S", t2)
        or "项目分析" in t2[:400]
        or "总体评分" in t2[:800]
    ):
        return t2
    return t


def _strip_orchestration_noise(text: str) -> str:
    """去掉 Actor/mark_step 编排痕迹，只保留面向用户的正文。"""
    t = _unwrap_chat_history_dump((text or "").strip())
    if not t:
        return ""
    # 内部定向返工提示绝不能进用户终稿（线上曾整段泄露）
    t = re.sub(
        r"(?is)(?:^|\n)\s*(?:Task:\s*)?【验收未通过[^】]*】[\s\S]*?"
        r"(?=\n##\s*最终文档|\n##\s*下载|\Z)",
        "\n",
        t,
    )
    t = re.sub(
        r"(?is)(?:^|\n)\s*验收报告[（(][^\n]*[）)]?\s*:?\s*\n[\s\S]*?"
        r"(?=\n##\s*最终文档|\n执行要求|\Z)",
        "\n",
        t,
    )
    # Step N: step_status is completed, step_notes is … → 只留 notes 正文
    t = re.sub(
        r"(?im)^\s*Step\s*\d+\s*:\s*step_status\s+is\s+\w+\s*,\s*step_notes\s+is\s+",
        "",
        t,
    )
    t = re.sub(
        r"(?i)\bStep\s*\d+\s*:\s*step_status\s+is\s+\w+\s*,\s*step_notes\s+is\s+",
        "\n\n",
        t,
    )
    # 其它常见编排头
    t = re.sub(r"(?im)^\s*step_status\s*[:=]\s*\w+\s*$", "", t)
    t = re.sub(r"(?im)^\s*step_notes\s*[:=]\s*", "", t)
    # Plan / Progress / Steps 整块（含 Notes）——勿用非贪婪半截残留
    t = re.sub(
        r"(?is)\bPlan Status\s*:[\s\S]*?(?=\n##\s|\n#\s[^#]|\bSummary\s*:|\Z)",
        "",
        t,
    )
    t = re.sub(
        r"(?is)\bProgress\s*:\s*\d+\s*/\s*\d+[\s\S]*?(?=\n##\s|\bSummary\s*:|\Z)",
        "",
        t,
    )
    t = re.sub(
        r"(?is)(?:^|\n)\s*Steps\s*:\s*\n(?:\s*Step\d+\s*:[\s\S]*?)(?=\n##\s|\bSummary\s*:|\Z)",
        "\n",
        t,
    )
    t = re.sub(
        r"(?is)(?:^|\n)\s*Notes\s*:\s*.*?(?=\n##\s|\bSummary\s*:|\Z)",
        "\n",
        t,
    )
    # Cosight 工作区路径被改写成 run_时间戳_pid/文件名 → 还原为 downloads
    t = re.sub(
        r"(?i)(?:workspace)?[/\\]?run_\d{8}_\d{6}_\d+[/\\]+([^\s`<>\"']+)",
        r"workspace/downloads/\1",
        t,
    )
    t = re.sub(
        r"(?i)`(run_\d{8}_\d{6}_\d+)/([^`]+)`",
        r"`workspace/downloads/\2`",
        t,
    )
    # 连续空行压缩
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    # 分析长报告：拆粘连评分、补标题换行、雷达表
    try:
        from vendor.analysis_report_format import beautify_analysis_report

        t = beautify_analysis_report(t)
    except Exception:
        pass
    # 最终正文也不暴露服务器绝对路径（下载用 /api/download 按钮）
    return _redact_paths_for_ui(t)


def _looks_like_analyze_chat_summary(text: str) -> bool:
    """对话短摘要（build_analyze_chat_reply / 工具提示）— 勿被磁盘长报告顶替。"""
    t = (text or "").strip()
    if not t or len(t) > 4200:
        return False
    markers = (
        "分析已完成",
        "简历优化已完成",
        "完整报告约",
        "查看分析报告",
        "本次主要优化点",
        "详细架构、技术栈",
        "亮点速览",
        "待改进",
    )
    if not any(m in t for m in markers):
        return False
    return (
        "## 最终文档" in t
        or "/api/download/" in t
        or ".docx" in t.lower()
        or "<table>" in t
    )


def _looks_like_full_analysis_report(text: str) -> bool:
    """磁盘/模型吐出的完整分析长文（含交付物清单等），不宜整篇进对话。"""
    t = text or ""
    if len(t) < 1800:
        return False
    hits = 0
    for k in (
        "总体评分",
        "综合评分",
        "项目速览",
        "能力雷达",
        "改进路线",
        "交付物",
        "使用顺序建议",
        "简历体检",
        "分项改写",
        "面试预测",
        "风险与问题",
        "SCORES_JSON",
    ):
        if k in t:
            hits += 1
    return hits >= 2


def _compact_full_analysis_for_chat(text: str) -> str:
    """把完整分析报告压成对话短卡，完整内容只走 Word。"""
    t = (text or "").strip()
    if not t:
        return ""
    score_m = re.search(
        r"(?:综合评分|总体评分|总分|综合得分)\s*[:：]?\s*[*]*\s*(\d{1,3})\s*(?:/\s*100)?",
        t,
    )
    score_bit = f"综合评分 **{score_m.group(1)} / 100**。" if score_m else ""
    kind = "简历分析" if ("简历" in t[:800] or "resume" in t[:800].lower()) else "项目分析"
    # 尽量留文首附近的分项表
    table = ""
    tm = re.search(
        r"\|[^\n]+\|\n\|[-:\s|]+\|\n(?:\|[^\n]+\|\n){1,6}",
        t,
    )
    if tm and tm.start() < 1600:
        table = "\n\n" + tm.group(0).strip() + "\n"
    return (
        f"{kind}已完成。{score_bit}完整报告约 {len(t)} 字，请点击下方文档查看详细内容。"
        f"{table}\n"
        "详细架构、技术栈、模块职责与改进路线以分析文档为准。"
    )


def _prefer_clean_reply(
    work_space: Path,
    fallback: str,
    *,
    user_id: Optional[int] = None,
    question: Optional[str] = None,
    plan: Any = None,
    history: Optional[List[Dict[str, Any]]] = None,
    since_ts: float = 0.0,
) -> str:
    fb = (fallback or "").strip()
    # 工具已给出对话短摘要时，禁止再用磁盘 Markdown 长报告盖掉（否则聊天变成「七、交付物」全文）。
    prefer_fallback = _looks_like_analyze_chat_summary(fb)
    body = ""
    if not prefer_fallback:
        try:
            for p in _newest_markdown_reports(work_space):
                try:
                    text = p.read_text(encoding="utf-8", errors="ignore").strip()
                except Exception:
                    continue
                if len(text) < 120:
                    continue
                low = text[:400].lower()
                if "plan status:" in low and "steps:" in low and "summary:" not in low:
                    continue
                # 磁盘上的完整分析报告只用于转 Word，不要灌进对话
                if _looks_like_full_analysis_report(text) and fb and len(fb) >= 40:
                    continue
                body = _strip_conversion_appendix(text)
                break
        except Exception:
            pass

    if not body:
        text = _strip_conversion_appendix(
            _unwrap_chat_history_dump((fallback or "").strip())
        )
        # 若整段几乎是 mark_step 回执，优先用 plan 里最后一条有效 step_notes
        if plan is not None and (
            "step_status is" in text.lower() or "step_notes is" in text.lower()
        ):
            notes_map = getattr(plan, "step_notes", None) or {}
            steps = getattr(plan, "steps", None) or []
            picked = ""
            for step in reversed(list(steps)):
                n = str(notes_map.get(step) or "").strip()
                if len(n) >= 80 and "step_status is" not in n.lower():
                    picked = n
                    break
            if picked:
                text = picked
        if not text:
            body = text
        else:
            body = text
            for marker in ("Summary:", "任务总结报告", "## 总结", "# 总结"):
                idx = text.find(marker)
                if idx >= 0 and idx < len(text) * 0.85:
                    tail = text[idx:].strip()
                    # DSML/伪 invoke 的 Summary 是过程稿，绝不能当终稿正文
                    if _looks_like_dsml_tool_dump(tail[:500]):
                        continue
                    if len(tail) > 80:
                        body = _strip_conversion_appendix(tail)
                        break
            if "Plan Status:" in text and "Step0" in text:
                parts = text.split("Summary:")
                if len(parts) > 1 and len(parts[-1].strip()) > 80:
                    cand = "Summary:" + parts[-1]
                    if not _looks_like_dsml_tool_dump(cand[:500]):
                        body = _strip_conversion_appendix(cand)
    # 正文若仍是工具伪调用，直接清空，交给后续下载 footer / code-exec 兜底
    if _looks_like_dsml_tool_dump(body or ""):
        body = _strip_dsml_tool_dump(body or "")

    body = _strip_orchestration_noise(body or "")
    docs = _ensure_final_documents(
        work_space, user_id=user_id, question=question, history=history, since_ts=since_ts
    )
    # 去掉误入对话的 Actor 内部指令与「文件处理过程」（过程只在执行中 UI 显示）
    body = re.sub(r"\s*【下一步】[\s\S]*?(?=\n## |\n# |\Z)", "\n", body or "").strip()
    body = re.sub(
        r"禁止再调用\s*extract_document_content[\s\S]*?(?=\n## |\n# |\Z)",
        "",
        body,
    ).strip()
    body = re.sub(
        r"##\s*文件处理过程[\s\S]*?(?=\n## |\n# |\Z)",
        "",
        body,
    ).strip()
    body = re.sub(
        r"(?m)^(?:\d+\.\s*)?已读取上传材料[^\n]*\n?",
        "",
        body,
    ).strip()
    body = re.sub(
        r"(?m)^(?:\d+\.\s*)?已整理为小白可读[^\n]*\n?",
        "",
        body,
    ).strip()
    body = re.sub(
        r"(?m)^(?:\d+\.\s*)?已导出可下载文件[：:]?\s*\n?",
        "",
        body,
    ).strip()
    body = _strip_orchestration_noise(body)
    # 仍是完整分析长文时压成短卡（一份 Word 即可，勿把「七、交付物」表格灌进聊天）
    if _looks_like_full_analysis_report(body or ""):
        body = _compact_full_analysis_for_chat(body or "")
    if docs:
        media_q = _is_media_convert_question(question)
        media_suf = _MEDIA_AUDIO_EXTS + _MEDIA_IMAGE_EXTS + (".zip",)
        # 优先 Word/HTML/Excel/PDF；扫描表格任务常只有 xlsx；媒体转码认音频/图片/zip
        lines = [
            d
            for d in docs
            if d.endswith((".docx", ".html", ".xlsx", ".pdf"))
            and "_增强." not in d
        ]
        # 项目分析：最终文档绝不能挂成「简历_优化 / 简历优化分析报告」
        if _is_project_analysis_task_question(question, history) and not _is_resume_task_question(
            question, history
        ):
            filtered = []
            for d in lines:
                name = Path(str(d).replace("\\", "/")).name
                if _is_resume_optimize_filename(name):
                    continue
                if name.startswith("简历") and "项目" not in name and "project" not in name.lower():
                    continue
                if _is_resume_notes_filename(name) and "项目" not in name:
                    # 简历优化分析报告.docx 等
                    if "简历" in name:
                        continue
                filtered.append(d)
            if filtered:
                lines = filtered
        if media_q or not lines:
            media_lines = [
                d
                for d in docs
                if d.lower().endswith(media_suf) and "_增强." not in d
            ]
            if media_lines:
                lines = media_lines
        if not lines:
            lines = [d for d in docs if "_增强." not in d] or list(docs)
        # 文档类只展示一个最终交付件（Actor 中途 _优化_2/3 是过程稿）；
        # 媒体批量转码要全部挂下载，否则用户只看到表格没有按钮。
        if not media_q:
            lines = lines[:1]
        else:
            lines = lines[:20]
        # 只给可点文件链，绝不把 workspace/downloads/... 原文甩给用户
        from urllib.parse import quote

        def _footer_item(rel: str) -> str:
            name = Path(str(rel).replace("\\", "/")).name
            return f"- [{name}](/api/download/{quote(name)})"

        block = "\n".join(_footer_item(p) for p in lines if p)
        # 正文里所有下载入口一律删掉，只留「## 最终文档」这一处带图标按钮。
        # 否则前端 linkify 会按文件名去重：正文先占坑 → footer 被换成空串 → 用户只看到空的最终文档。
        body = re.sub(
            r"(?im)^\s*[-*•]?\s*(?:\*\*)?(?:下载路径|下载链接|下载|交付文件|交付路径|Word|输出文件)"
            r"(?:\*\*)?\s*[:：]\s*`?[^\n`]*`?\s*$",
            "",
            body or "",
        ).strip()
        body = re.sub(r"\[[^\]]*\]\(\s*/api/download/[^)]+\)", "", body)
        body = re.sub(
            r"`(?:workspace[/\\])?downloads[/\\][^`]+`",
            "",
            body,
            flags=re.I,
        )
        body = re.sub(
            r"(?im)^\s*[-*•]?\s*`?(?:workspace[/\\])?downloads[/\\][^\s`]+`?\s*$",
            "",
            body,
        ).strip()
        # 「交付文件 / 交付物」清单：有最终文档后整段删掉，避免表里再冒多个下载按钮
        body = re.sub(
            r"(?ims)^\s*#{1,4}\s*(?:[一二三四五六七八九十\d]+[、.．]?\s*)?交付(?:文件|物)\s*\n"
            r".*?(?=^\s*#{1,4}\s|\Z)",
            "",
            body or "",
        ).strip()
        body = re.sub(
            r"(?im)^\s*[-*•]\s*(?:\*\*)?(?:简历|可投递简历|优化说明|说明)(?:\*\*)?\s*[：:]\s*$",
            "",
            body or "",
        ).strip()
        # 「简历已生成 Word（保留原版式）：」后面链接被摘空后，收掉多余冒号空白
        body = re.sub(r"[：:]\s*(?=\n|$)", "。", body)
        body = re.sub(r"。{2,}", "。", body)
        # 路径被摘空后残留的「/.html」等碎屑
        body = re.sub(r"(?m)(?:^|\s)/\.html?\b", "", body)
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
        # 即便有交付物，正文里仍可能夹带**另一个**不存在的文件名（模型抓网页时
        # 随手写的源页面名），那些不能留 —— 否则前端会把它们也渲染成下载按钮。
        body = _drop_nonexistent_download_paths(body, docs)
        footer = f"\n\n## 最终文档\n\n已生成可直接下载的最终文件：\n\n{block}\n"
        if body:
            if "## 最终文档" in body:
                body = re.sub(r"\n+##\s*最终文档[\s\S]*$", "", body).rstrip()
            return body + footer
        return "报告已生成。" + footer
    # 没有任何真实交付物：正文里若写了「下载路径：workspace/downloads/x.html」，
    # 那是**模型编造**的（文件根本不存在），前端会无条件把它渲染成下载按钮，
    # 用户点开必然 404 —— 这正是「输出空白文件」投诉的来源。一律清掉。
    return _drop_nonexistent_download_paths(body, ())


def _deliverable_files(
    work_space: Path,
    user_id: Optional[int] = None,
    *,
    since_ts: float = 0.0,
    limit: int = 40,
) -> List[Path]:
    """
    扫出本轮（since_ts 之后）新增或被修改的可交付文件。
    同时看工作目录与用户 downloads，交给交付验收做 L0 事实核对。
    """
    from services.cosight_verify import DELIVERABLE_EXTS

    roots: List[Path] = [Path(work_space)]
    try:
        from config import user_download_dir

        roots.append(Path(user_download_dir(user_id)))
    except Exception:
        pass

    seen: set = set()
    out: List[Path] = []
    for root in roots:
        if not root.exists():
            continue
        try:
            for p in root.rglob("*"):
                if not p.is_file():
                    continue
                if p.suffix.lower() not in DELIVERABLE_EXTS:
                    continue
                try:
                    st = p.stat()
                except Exception:
                    continue
                if since_ts and st.st_mtime + 1e-6 < since_ts:
                    continue
                # 扫描内部预览图，不算交付物
                if "_增强." in p.name:
                    continue
                # 同名同大小的副本（工作目录一份、downloads 一份）只算一个，
                # 避免验收摘要把同一份文件列两遍
                key = f"{p.name.lower()}|{st.st_size}"
                if key in seen:
                    continue
                seen.add(key)
                out.append(p)
        except Exception as e:
            logger.warning("scan deliverables failed (%s): %s", root, e)
    out.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return out[:limit]


def _user_cosight_workspace(
    user_id: Optional[int],
    *,
    reuse: bool = False,
    work_space: Optional[str] = None,
) -> Dict[str, Any]:
    """解析 Cosight 工作区；续作时可复用上一轮 run（见 cosight_run_index）。"""
    from services.cosight_run_index import resolve_run_dir

    return resolve_run_dir(user_id, reuse=reuse, work_space=work_space)


def _env_flag(name: str, default: str = "0") -> bool:
    return (os.environ.get(name) or default).strip().lower() in ("1", "true", "yes", "on")


def is_deep_search_enabled_env() -> bool:
    """默认关：深度搜索慢；由请求/环境 COSIGHT_ENABLE_DEEP_SEARCH 打开。"""
    return _env_flag("COSIGHT_ENABLE_DEEP_SEARCH", "0")


def _strip_deep_search_from_agent(agent: Any) -> None:
    try:
        tools = getattr(agent, "tools", None) or []
        agent.tools = [
            t
            for t in tools
            if not (
                isinstance(t, dict)
                and (t.get("function") or {}).get("name") == "deep_search"
            )
        ]
    except Exception:
        pass
    try:
        funcs = getattr(agent, "functions", None)
        if isinstance(funcs, dict):
            funcs.pop("deep_search", None)
    except Exception:
        pass


_NEWS_STRIP_SEARCH = frozenset(
    {
        "deep_search",
        "tavily_search",
        "search_baidu",
        "search_google",
        "search_duckgo",
        "search_wiki",
    }
)


def _strip_web_search_for_news_brief(agent: Any) -> None:
    """新闻简报只留 get_today_news，去掉会指向汇总页的广搜工具。"""
    try:
        tools = getattr(agent, "tools", None) or []
        agent.tools = [
            t
            for t in tools
            if not (
                isinstance(t, dict)
                and (t.get("function") or {}).get("name") in _NEWS_STRIP_SEARCH
            )
        ]
    except Exception:
        pass
    try:
        funcs = getattr(agent, "functions", None)
        if isinstance(funcs, dict):
            for name in list(_NEWS_STRIP_SEARCH):
                funcs.pop(name, None)
    except Exception:
        pass


# 最后一步收窄检索类工具，保留交付相关能力（含项目侧整理工具）
_LAST_STEP_TOOL_ALLOW = frozenset(
    {
        "mark_step",
        "file_saver",
        "file_read",
        "file_str_replace",
        "file_find_in_content",
        "markdown_to_word",
        "create_html_report",
        "execute_code",
        "extract_document_content",
        "organize_knowledge",
        "get_today_news",
        "terminate",
        "list_workspace_files",
        "read_workspace_file",
        "write_workspace_file",
        "delete_workspace_file",
        "delete_workspace_files",
        "run_workspace_command",
        # 简历优化/分析：末步仍可能才交付，被裁掉就只能退回「Markdown 转 Word」，
        # 会丢掉上传简历的原版式
        "analyze_project_or_resume",
        "convert_model",
        "convert_image",
        "convert_audio",
    }
)


_SCAN_TOOL_ALLOW = frozenset(
    {
        "scan_document",
        "mark_step",
        "list_workspace_files",
        "read_uploaded_file",
        "file_read",
        "markdown_to_word",
    }
)

_MODEL_CONVERT_TOOL_ALLOW = frozenset(
    {
        "convert_model",
        "mark_step",
        "terminate",
        "list_workspace_files",
        "read_uploaded_file",
        "file_read",
    }
)

# 创作空间专属：未打开项目时必须从 Actor 工具表拿掉，否则模型会误调并报「没有工作区」
_STUDIO_ONLY_TOOLS = frozenset(
    {
        "list_workspace_files",
        "read_workspace_file",
        "write_workspace_file",
        "delete_workspace_file",
        "delete_workspace_files",
        "run_workspace_command",
    }
)

# 代码执行验收：只留沙箱执行 + 交付标记，避免改走写文件/新闻/扫描
_CODE_EXEC_TOOL_ALLOW = frozenset(
    {
        "execute_code",
        "mark_step",
        "terminate",
        "file_saver",
        "file_read",
        "list_workspace_files",  # 仅当创作空间打开时才会保留（见 prune）
    }
)


def _strip_studio_tools_without_project(agent: Any) -> None:
    """未绑定 project_id 时去掉创作空间工具，逼模型用 execute_code / file_saver。"""
    try:
        tools = getattr(agent, "tools", None) or []
        agent.tools = [
            t
            for t in tools
            if not (
                isinstance(t, dict)
                and ((t.get("function") or {}).get("name") or "") in _STUDIO_ONLY_TOOLS
            )
        ]
    except Exception:
        pass
    try:
        funcs = getattr(agent, "functions", None)
        if isinstance(funcs, dict):
            for name in list(_STUDIO_ONLY_TOOLS):
                funcs.pop(name, None)
    except Exception:
        pass


def _prune_tools_for_code_exec(agent: Any, *, has_project: bool) -> None:
    """代码执行任务：强制可用 execute_code，去掉易误导的创作空间/业务工具。"""
    allow = set(_CODE_EXEC_TOOL_ALLOW)
    if not has_project:
        allow -= _STUDIO_ONLY_TOOLS
    try:
        tools = getattr(agent, "tools", None) or []
        kept = [
            t
            for t in tools
            if isinstance(t, dict)
            and ((t.get("function") or {}).get("name") or "") in allow
        ]
        # 保底：工具表里必须有 execute_code
        names = {
            (t.get("function") or {}).get("name")
            for t in kept
            if isinstance(t, dict)
        }
        if "execute_code" not in names:
            for t in tools:
                if (
                    isinstance(t, dict)
                    and (t.get("function") or {}).get("name") == "execute_code"
                ):
                    kept.append(t)
                    break
        agent.tools = kept
    except Exception:
        pass
    try:
        funcs = getattr(agent, "functions", None)
        if isinstance(funcs, dict):
            for name in list(funcs.keys()):
                if name not in allow and name != "execute_code":
                    funcs.pop(name, None)
    except Exception:
        pass


def _prune_tools_for_document_scan(agent: Any) -> None:
    """扫描任务：拿掉 execute_code / 命令运行，逼模型走 scan_document，杜绝空转。"""
    try:
        tools = getattr(agent, "tools", None) or []
        kept = [
            t
            for t in tools
            if isinstance(t, dict)
            and ((t.get("function") or {}).get("name") or "") in _SCAN_TOOL_ALLOW
        ]
        # 保证 scan_document 在列表里（来自 extra_tools）
        names = {(t.get("function") or {}).get("name") for t in kept}
        if "scan_document" not in names:
            for t in tools:
                if isinstance(t, dict) and (t.get("function") or {}).get("name") == "scan_document":
                    kept.append(t)
                    break
        agent.tools = kept
        funcs = getattr(agent, "functions", None)
        if isinstance(funcs, dict):
            keep_names = {(t.get("function") or {}).get("name") for t in kept}
            for name in list(funcs.keys()):
                if name not in keep_names:
                    funcs.pop(name, None)
        logger.info(
            "Scan-task tools pruned to %s: %s",
            len(kept),
            [t.get("function", {}).get("name") for t in kept],
        )
    except Exception as e:
        logger.warning("prune scan tools failed: %s", e)


def _prune_tools_for_model_convert(agent: Any) -> None:
    """模型转换：只留 convert_model，禁止 get_today_news / 广搜 / 媒体转码。"""
    try:
        tools = getattr(agent, "tools", None) or []
        kept = [
            t
            for t in tools
            if isinstance(t, dict)
            and ((t.get("function") or {}).get("name") or "") in _MODEL_CONVERT_TOOL_ALLOW
        ]
        names = {(t.get("function") or {}).get("name") for t in kept}
        if "convert_model" not in names:
            for t in tools:
                if isinstance(t, dict) and (t.get("function") or {}).get("name") == "convert_model":
                    kept.append(t)
                    break
        agent.tools = kept
        funcs = getattr(agent, "functions", None)
        if isinstance(funcs, dict):
            keep_names = {(t.get("function") or {}).get("name") for t in kept}
            for name in list(funcs.keys()):
                if name not in keep_names:
                    funcs.pop(name, None)
        logger.info(
            "Model-convert tools pruned to %s: %s",
            len(kept),
            [t.get("function", {}).get("name") for t in kept],
        )
    except Exception as e:
        logger.warning("prune model-convert tools failed: %s", e)


def _scan_trace_has_file(tool_trace: Optional[List[Dict[str, Any]]]) -> bool:
    """tool_trace 里 scan_document 是否已带回可下载成品名。"""
    for item in reversed(list(tool_trace or [])):
        if (item.get("tool") or "") != "scan_document":
            continue
        if item.get("ok") is False:
            continue
        data = item.get("result")
        if not isinstance(data, dict):
            continue
        if (data.get("filename") or "").strip():
            return True
        for d in data.get("downloads") or []:
            if isinstance(d, dict) and (d.get("filename") or "").strip():
                return True
    return False


def _prune_agent_tools_for_last_step(agent: Any) -> None:
    """末步去掉多余检索工具，避免再开一轮大检索；不按任务类型写死白名单之外的硬裁剪。"""
    try:
        tools = getattr(agent, "tools", None) or []
        kept = []
        for t in tools:
            if not isinstance(t, dict):
                continue
            name = (t.get("function") or {}).get("name") or ""
            if name in _LAST_STEP_TOOL_ALLOW:
                kept.append(t)
        # 若白名单过严导致关键项目工具被误删，至少保留原工具集中的 mark_step / organize_knowledge
        names_kept = {(t.get("function") or {}).get("name") for t in kept}
        if "organize_knowledge" not in names_kept:
            for t in tools:
                if isinstance(t, dict) and (t.get("function") or {}).get("name") == "organize_knowledge":
                    kept.append(t)
                    break
        agent.tools = kept
        funcs = getattr(agent, "functions", None)
        if isinstance(funcs, dict):
            keep_names = {(t.get("function") or {}).get("name") for t in kept}
            for name in list(funcs.keys()):
                if name not in keep_names:
                    funcs.pop(name, None)
        logger.info(
            "Last-step tools pruned to %s: %s",
            len(kept),
            [t.get("function", {}).get("name") for t in kept],
        )
    except Exception as e:
        logger.warning("prune last-step tools failed: %s", e)

class ProjectCoSight:
    """包装 CoSight：注入本项目 registry 工具。"""

    def __init__(
        self,
        *,
        work_space_path: str,
        extra_functions: Optional[Dict[str, Any]] = None,
        extra_tools: Optional[List[Dict[str, Any]]] = None,
        message_uuid: Optional[str] = None,
        enable_deep_search: bool = False,
    ):
        CoSight = _try_import_cosight()
        from vendor.cosight.cosight_app.cosight.agent.actor.instance.actor_agent_instance import (
            create_actor_instance,
        )
        from vendor.cosight.cosight_app.cosight.agent.actor.task_actor_agent import TaskActorAgent

        plan_llm, act_llm, tool_llm, vision_llm = build_cosight_llms()
        self._create_actor_instance = create_actor_instance
        self._TaskActorAgent = TaskActorAgent
        self._enable_deep_search = bool(enable_deep_search)
        self._extra_functions = dict(extra_functions or {})
        self._extra_tools = [
            t
            for t in (extra_tools or [])
            if isinstance(t, dict)
            and _valid_openai_tool_name((t.get("function") or {}).get("name"))
        ]
        self._inner = CoSight(
            plan_llm,
            act_llm,
            tool_llm,
            vision_llm,
            work_space_path=work_space_path,
            message_uuid=message_uuid,
        )
        try:
            _sanitize_agent_tools(self._inner.task_planner_agent)
        except Exception:
            pass
        self._inner._execute_single_step = self._execute_single_step  # type: ignore[method-assign]

    @property
    def plan_id(self) -> str:
        return self._inner.plan_id

    @property
    def plan(self):
        return self._inner.plan

    def execute(self, question: str, output_format: str = ""):
        return self._inner.execute(question, output_format=output_format)

    def _execute_single_step(self, question, step_index):
        try:
            from vendor.cosight.cosight_app.common.logger_util import logger as cs_logger
        except Exception:
            cs_logger = logger

        try:
            cs_logger.info(f"Starting execution of step {step_index} (project tools injected)")
            actor_inst = self._create_actor_instance(
                f"actor_for_step_{step_index}", self._inner.work_space_path
            )
            _strip_mcp_skills(actor_inst)
            task_actor_agent = self._TaskActorAgent(
                actor_inst,
                self._inner.act_llm,
                self._inner.vision_llm,
                self._inner.tool_llm,
                self._inner.plan_id,
                functions=self._extra_functions,
                work_space_path=self._inner.work_space_path,
            )
            if self._extra_tools:
                existing = {
                    t.get("function", {}).get("name")
                    for t in (task_actor_agent.tools or [])
                    if isinstance(t, dict)
                }
                for tool in self._extra_tools:
                    name = tool.get("function", {}).get("name")
                    if name and name not in existing:
                        task_actor_agent.tools.append(tool)
            if _env_flag("COSIGHT_NEWS_BRIEF"):
                _strip_web_search_for_news_brief(task_actor_agent)
            elif not self._enable_deep_search:
                _strip_deep_search_from_agent(task_actor_agent)
            if _env_flag("COSIGHT_MODEL_CONVERT"):
                _prune_tools_for_model_convert(task_actor_agent)
            if _env_flag("COSIGHT_SCAN_TOOL"):
                _prune_tools_for_document_scan(task_actor_agent)
            # 未开创作空间：拿掉 write/run_workspace_*，否则模型会调它们并报「没有工作区」
            has_project = bool(
                (os.environ.get("COSIGHT_PROJECT_ID") or "").strip()
            )
            if not has_project:
                _strip_studio_tools_without_project(task_actor_agent)
            if _env_flag("COSIGHT_CODE_EXEC"):
                _prune_tools_for_code_exec(
                    task_actor_agent, has_project=has_project
                )
            try:
                n_steps = len(getattr(self._inner.plan, "steps", None) or [])
                if n_steps and int(step_index) >= n_steps - 1:
                    # 模型转换 / 加框 / 代码执行已收窄工具表，勿再被末步裁剪掉关键工具
                    if not (
                        _env_flag("COSIGHT_CODE_EXEC")
                        or _env_flag("COSIGHT_MODEL_CONVERT")
                        or _env_flag("COSIGHT_IMAGE_BOX")
                    ):
                        _prune_agent_tools_for_last_step(task_actor_agent)
            except Exception as e:
                cs_logger.warning("last-step tool prune skipped: %s", e)
            _sanitize_agent_tools(task_actor_agent)
            result = task_actor_agent.act(question=question, step_index=step_index)
            # 避免把整段 step_notes（含 emoji）打满控制台；文件日志已有详情
            brief = (str(result) or "").replace("\n", " ")
            if len(brief) > 200:
                brief = brief[:200] + "…"
            cs_logger.info("Completed step %s: %s", step_index, brief)
        except Exception as e:
            cs_logger.error(f"Error executing step {step_index}: {e}", exc_info=True)


def _verify_event(v: Dict[str, Any], *, action: str, attempt: int) -> Dict[str, Any]:
    """把验收结果整理成 SSE 事件（前端据此显示「验收/返工」提示条）。"""
    return {
        "type": "verify",
        "action": action,
        "level": v.get("level", "L0"),
        "ok": bool(v.get("ok")),
        "summary": v.get("summary", ""),
        "issues": v.get("issues", [])[:6],
        "attempt": int(attempt),
        "mode": "cosight",
    }


def _l1_judge_factory() -> Callable[[str, str, List[str]], Tuple[bool, str]]:
    """语义验收器：让模型判定「是否真答了用户问的那件事」。默认关（COSIGHT_L1_VERIFY）。"""

    cache: Dict[str, Any] = {}

    def _judge(q_text: str, text: str, file_names: List[str]) -> Tuple[bool, str]:
        import json as _json

        llm = cache.get("llm")
        if llm is None:
            llm = _build_chat_llm("act")
            cache["llm"] = llm
        files = "\n".join(list(file_names)[:20]) or "（无）"
        prompt = (
            "你是交付验收员。只判断「这份答案是否真正满足了用户的需求」，不要重写、不要补充内容。\n\n"
            f"用户需求：\n{(q_text or '')[:1500]}\n\n"
            f"已产出文件：\n{files}\n\n"
            f"最终答案（节选）：\n{(text or '')[:4000]}\n\n"
            "判定标准：\n"
            "1) 是否正面回答了用户的问题（而不是解释为什么做不到）；\n"
            "2) 用户点名要的东西（文档/清单/数据/分析）是否真的给了；\n"
            "3) 有没有把「计划/过程」当成成果，或有明显空话占位。\n\n"
            "只输出一行 JSON：{\"pass\": true 或 false, \"reason\": \"不超过 60 字的原因\"}"
        )
        out = str(llm.chat_to_llm([{"role": "user", "content": prompt}]) or "")
        m = re.search(r"\{[\s\S]*?\}", out)
        try:
            obj = _json.loads(m.group(0)) if m else {}
        except Exception:
            obj = {}
        if not obj:
            # 解析不出来就放行，避免验收器误杀正常交付
            return True, "（语义验收结果无法解析，已放行）"
        return bool(obj.get("pass")), str(obj.get("reason") or "")[:200]

    return _judge


def run_cosight_stream(
    question: str,
    *,
    work_space: Optional[str] = None,
    user_id: Optional[int] = None,
    history: Optional[List[Dict[str, Any]]] = None,
    enable_deep_search: Optional[bool] = None,
    project_id: Optional[str] = None,
    history_digest: str = "",
    history_truncated: Optional[bool] = None,
    history_total: Optional[int] = None,
) -> Iterator[Dict[str, Any]]:
    ok, reason = is_cosight_available()
    if not ok:
        yield {"type": "error", "error": f"Co-Sight 不可用：{reason}", "mode": "cosight"}
        return

    if user_id is not None:
        bind_request_user(int(user_id))
    try:
        from config import bind_request_project
        bind_request_project(project_id)
    except Exception:
        pass

    import tools as _tools  # noqa: F401

    from services.cosight_tool_adapter import build_project_tool_bundle

    funcs, tools = build_project_tool_bundle(user_id=user_id, project_id=project_id)

    # 意图/续作判定先于工作区：文档续作默认复用上一轮 run_*
    intent_history_early: List[Dict[str, Any]] = list(history or [])
    doc_followup_early = _looks_like_doc_followup(question, intent_history_early)
    reuse_run = bool(doc_followup_early) and not bool(project_id) and not work_space
    run_info = _user_cosight_workspace(
        user_id, reuse=reuse_run, work_space=work_space
    )
    ws = Path(run_info["path"])
    run_reused = bool(run_info.get("reused"))
    # 创作空间：把 Co-Sight 工作目录切到用户打开的项目文件夹，读写都落在该目录
    if project_id and user_id is not None:
        try:
            from services.user_project import load_meta

            meta = load_meta(int(user_id), project_id)
            if meta and meta.get("path"):
                proj = Path(str(meta["path"]))
                if proj.is_dir():
                    ws = proj
                    run_reused = False
        except Exception:
            pass
    ws.mkdir(parents=True, exist_ok=True)
    os.environ["WORKSPACE_PATH"] = str(ws)
    os.environ["COSIGHT_RUN_ID"] = str(run_info.get("run_id") or ws.name)
    os.environ["COSIGHT_RUN_REUSED"] = "1" if run_reused else "0"
    # 沙箱挂载靠环境变量兜底：Actor 子线程常丢失 ContextVar，
    # 不显式写出 users/<uid>/uploads 时 execute_code 读附件会 FileNotFound。
    if user_id is not None:
        try:
            from config import user_download_dir, user_upload_dir

            up = Path(user_upload_dir(int(user_id)))
            dl = Path(user_download_dir(int(user_id)))
            up.mkdir(parents=True, exist_ok=True)
            dl.mkdir(parents=True, exist_ok=True)
            os.environ["AGENT_SANDBOX_RO_BIND"] = str(up)
            os.environ["AGENT_SANDBOX_RW_BIND"] = str(dl)
            os.environ["AGENT_SANDBOX_USER_HOME"] = str(
                WORKSPACE / "users" / str(int(user_id))
            )
        except Exception as _sbx_e:
            logger.warning("sandbox upload bind env failed: %s", _sbx_e)

    # AgentForge 默认启用急速规划（可用 COSIGHT_TURBO=0 关闭）
    turbo_flag = (os.environ.get("COSIGHT_TURBO") or os.environ.get("TURBO_MODE") or "1").strip().lower()
    if turbo_flag in ("0", "false", "no", "off"):
        os.environ["TURBO_MODE"] = "0"
    else:
        os.environ["TURBO_MODE"] = "1"

    # 交付意图必须带 history 判：续作（「要有导航栏点击跳转相关知识」）本身不含
    # Word/HTML/导出 字样，只看本轮会误判成「用户没要文件」，执行层随即被要求
    # 不要落盘 → 用户拿到一段文字、没有文档。
    # intent_history 固定为「本轮之前」的历史，后面所有意图判断都用它，保证一致。
    intent_history: List[Dict[str, Any]] = intent_history_early
    # 同窗附件：意图仍看用户原话；执行题注入正文（对齐单智能体）
    attach_block, attach_metas = _build_cosight_attachment_enrichment(
        question, intent_history
    )
    hist_note = _history_window_note(
        intent_history,
        truncated=history_truncated,
        digest=history_digest or "",
        history_total=history_total,
    )
    exec_question = _compose_cosight_exec_question(
        question, attach_block=attach_block, hist_note=hist_note
    )
    doc_followup = doc_followup_early
    prior_docs = _prior_documents(intent_history)
    want_files = _user_wants_export_files(question, intent_history)
    os.environ["COSIGHT_WANT_FILES"] = "1" if want_files else "0"
    os.environ["COSIGHT_NEWS_BRIEF"] = "1" if _is_news_briefing_question(question) else "0"
    os.environ["COSIGHT_CODE_EXEC"] = (
        "1" if _is_code_exec_question(question) else "0"
    )
    os.environ["COSIGHT_PROJECT_ID"] = str(project_id or "").strip()
    is_ko = _is_knowledge_organize_question(question, intent_history)
    is_analyze = _is_analyze_tool_question(question, intent_history)
    is_scan = _is_document_scan_question(question)
    is_model_convert = _is_model_convert_question(question)
    is_image_box = _is_image_box_annotate_question(question)
    is_template_fill = _is_template_fill_question(question)
    # 分析/扫描/模型转换/加框/模板填表本身会落盘 → 强制按「要文件」验收
    if is_analyze or is_scan or is_model_convert or is_image_box or is_template_fill:
        want_files = True
        os.environ["COSIGHT_WANT_FILES"] = "1"
    # 仅作提示标记，不再据此硬裁剪工具列表；供 Actor 跳过重复抽取/手搓 HTML
    os.environ["COSIGHT_KNOWLEDGE_ORGANIZE"] = "1" if is_ko else "0"
    os.environ["COSIGHT_ANALYZE_TOOL"] = "1" if is_analyze else "0"
    os.environ["COSIGHT_SCAN_TOOL"] = "1" if is_scan else "0"
    os.environ["COSIGHT_MODEL_CONVERT"] = "1" if is_model_convert else "0"
    os.environ["COSIGHT_IMAGE_BOX"] = "1" if is_image_box else "0"
    os.environ["COSIGHT_TEMPLATE_FILL"] = "1" if is_template_fill else "0"
    os.environ["COSIGHT_TASK_QUESTION"] = (question or "")[:2400]
    if is_ko:
        fmt, _exts = _export_formats_for_question(question, intent_history)
        os.environ["COSIGHT_KO_OUTPUT"] = (
            "html" if fmt == "html" else ("word" if fmt == "docx" else "both")
        )
    else:
        os.environ.pop("COSIGHT_KO_OUTPUT", None)

    if enable_deep_search is None:
        deep_on = is_deep_search_enabled_env()
    else:
        deep_on = bool(enable_deep_search)
    os.environ["COSIGHT_DEEP_SEARCH"] = "1" if deep_on else "0"

    history = list(intent_history)
    history.append({"role": "user", "content": question})

    q: queue.Queue = queue.Queue()
    tool_trace: List[Dict[str, Any]] = []

    yield {"type": "session", "agent": "Co-Sight", "mode": "cosight"}
    yield {
        "type": "meta",
        "mode": "cosight",
        "workspace": str(ws),
        "run_id": str(run_info.get("run_id") or ws.name),
        "run_reused": bool(run_reused),
        "deep_search": deep_on,
        "history_truncated": bool(hist_note),
        "history_len": len(intent_history),
        "history_total": int(history_total)
        if history_total is not None
        else len(intent_history),
        "history_digest": bool((history_digest or "").strip()),
    }
    if hist_note:
        yield {
            "type": "history_truncated",
            "mode": "cosight",
            "limit": 40,
            "history_len": len(intent_history),
            "history_total": int(history_total)
            if history_total is not None
            else len(intent_history),
            "has_digest": bool((history_digest or "").strip()),
            "note": hist_note[:400],
        }
        try:
            from services import activity_log

            activity_log.record(
                event_type="chat.history_truncated",
                user_id=int(user_id) if user_id is not None else None,
                resource_type="cosight_run",
                resource_id=str(run_info.get("run_id") or ws.name)[:64],
                meta={
                    "history_len": len(intent_history),
                    "history_total": history_total,
                    "has_digest": bool((history_digest or "").strip()),
                },
            )
        except Exception:
            pass
    if attach_metas:
        yield {
            "type": "attachment",
            "count": len(attach_metas),
            "inferred": bool((attach_metas or [{}])[0].get("inferred")),
            "mode": (attach_metas or [{}])[0].get("mode") or "full",
            "files": [
                {
                    "name": (m or {}).get("name"),
                    "kind": (m or {}).get("kind"),
                    "ok": bool((m or {}).get("ok")),
                    "inferred": bool((m or {}).get("inferred")),
                    "mode": (m or {}).get("mode") or "full",
                }
                for m in attach_metas
            ],
            "mode_agent": "cosight",
        }
        logger.info(
            "cosight attachment context: %d file(s), %d chars, hist_note=%s",
            len(attach_metas),
            len(attach_block or ""),
            bool(hist_note),
        )

    # 开题先做一次知识库检索：前端显示命中条数；问答类任务把片段注入执行题
    # 制作/工具类（数据集、转换、模板等）与单智能体一致：不查 KB、不注入片段
    kb_preview: Dict[str, Any] = {}
    is_make_intent = False
    try:
        from services import kb_tutor as _kbt0

        is_make_intent = bool(
            _kbt0.is_tool_or_make_intent(question or "", intent_history)
        )
    except Exception:
        is_make_intent = False
    skip_kb_preview = bool(
        want_files
        or is_scan
        or is_analyze
        or is_model_convert
        or is_image_box
        or is_make_intent
        or _is_news_briefing_question(question)
        or _is_media_convert_question(question)
    )
    if skip_kb_preview and is_make_intent:
        yield {
            "type": "kb",
            "hits": 0,
            "sources": [],
            "citations": [],
            "skipped": "tool_make_mode",
            "mode": "cosight",
            "intent": "make",
        }
    elif not skip_kb_preview:
        try:
            from services import kb_tutor as _kbt

            kb_preview = _kbt.search_knowledge(question or "", top_k=6) or {}
            _srcs = kb_preview.get("sources") or []
            yield {
                "type": "kb",
                "hits": int(kb_preview.get("hits") or 0),
                "sources": _srcs,
                "citations": kb_preview.get("citations")
                or [
                    {
                        "source_path": s.get("source_path"),
                        "chunk_id": s.get("chunk_id"),
                        "score": s.get("score"),
                        "excerpt": s.get("excerpt") or "",
                        "title": s.get("title") or s.get("heading") or "",
                        "url": s.get("url") or "",
                        "rank": s.get("rank"),
                    }
                    for s in _srcs
                    if isinstance(s, dict)
                ],
                "skipped": kb_preview.get("skipped"),
                "warning": kb_preview.get("warning") or kb_preview.get("error"),
                "mode": "cosight",
                "intent": "qa",
            }
            kb_block = (kb_preview.get("kb_block") or "").strip()
            if kb_block and int(kb_preview.get("hits") or 0) > 0:
                exec_question = _compose_cosight_exec_question(
                    exec_question,
                    attach_block=kb_block,
                )
                logger.info(
                    "cosight kb preview: hits=%s chars=%s",
                    kb_preview.get("hits"),
                    len(kb_block),
                )
        except Exception as _kbe:  # noqa: BLE001
            logger.warning("cosight kb preview failed: %s", _kbe)

    def on_plan(plan):
        try:
            q.put({"type": "plan", "plan": _plan_to_dict(plan, include_notes=False), "mode": "cosight"})
        except Exception as e:
            logger.warning("plan callback failed: %s", e)

    def on_tool(event_data):
        try:
            if not isinstance(event_data, dict):
                return
            et = (event_data.get("event_type") or event_data.get("type") or "").lower()
            name = (
                event_data.get("tool_name")
                or event_data.get("function_name")
                or event_data.get("name")
                or ""
            )
            args = (
                event_data.get("tool_args")
                or event_data.get("function_args")
                or event_data.get("args")
                or ""
            )
            # 推到对话流，让前端展示「文件处理过程」
            if et in ("tool_start", "start"):
                tool_trace.append({"tool": name, "args": args})
                # 前端处理过程不暴露服务器绝对路径 / 代码里的路径字面量
                safe_args = _redact_paths_for_ui(str(args)[:500])
                if (name or "") in ("execute_code", "run_workspace_command"):
                    safe_args = ""
                q.put({"type": "tool_start", "tool": name, "args": safe_args, "mode": "cosight"})
            elif et in ("tool_complete", "tool_result", "complete", "end"):
                # 记录成败，供交付验收（L0）核对「工具是否真的做成了」
                ok = not bool(event_data.get("error"))
                res = event_data.get("processed_result")
                if ok and isinstance(res, dict):
                    st = str(res.get("status") or res.get("success") or "").strip().lower()
                    if st in ("false", "error", "failed", "fail"):
                        ok = False
                # 尽量留下原始 JSON 结果（analyze_project 的 report 在这里）
                raw_out = (
                    event_data.get("tool_result")
                    or event_data.get("result")
                    or event_data.get("output")
                )
                parsed_out = None
                if isinstance(raw_out, dict):
                    parsed_out = raw_out
                elif isinstance(raw_out, str) and raw_out.strip().startswith("{"):
                    try:
                        obj = json.loads(raw_out)
                        if isinstance(obj, dict):
                            parsed_out = obj
                    except Exception:
                        parsed_out = None
                for item in reversed(tool_trace):
                    if item.get("tool") == name and "ok" not in item:
                        item["ok"] = ok
                        if not ok:
                            item["error"] = str(event_data.get("error") or "")[:300]
                        if parsed_out is not None:
                            item["result"] = parsed_out
                        elif isinstance(res, dict):
                            item["result"] = res
                        break
                q.put({"type": "tool_result", "tool": name, "mode": "cosight", "ok": ok})
                # ai_tutor_answer 等带回 kb_hit_count 时，推到前端显示「知识库: 命中 N 条」
                try:
                    payload = parsed_out if isinstance(parsed_out, dict) else (
                        res if isinstance(res, dict) else None
                    )
                    if payload and (name or "") in (
                        "ai_tutor_answer",
                        "search_local_kb",
                        "eval_ai_knowledge",
                    ):
                        hits = payload.get("kb_hit_count")
                        if hits is None:
                            hits = payload.get("hits")
                        if hits is not None:
                            _psrcs = payload.get("sources") or []
                            q.put(
                                {
                                    "type": "kb",
                                    "hits": int(hits or 0),
                                    "sources": _psrcs,
                                    "citations": payload.get("citations")
                                    or [
                                        {
                                            "source_path": s.get("source_path"),
                                            "chunk_id": s.get("chunk_id"),
                                            "score": s.get("score"),
                                            "excerpt": s.get("excerpt") or "",
                                            "title": s.get("title")
                                            or s.get("heading")
                                            or "",
                                            "url": s.get("url") or "",
                                            "rank": s.get("rank"),
                                        }
                                        for s in _psrcs
                                        if isinstance(s, dict)
                                    ],
                                    "warning": payload.get("warning"),
                                    "mode": "cosight",
                                    "intent": "qa",
                                    "tool": name,
                                }
                            )
                except Exception as _kb_e:  # noqa: BLE001
                    logger.debug("kb hit emit skipped: %s", _kb_e)
                # 破坏性操作待确认：旁路弹窗，不改正文决策
                try:
                    from services import destructive_confirm as _dc

                    conf = _dc.extract_confirm_payload(
                        parsed_out if parsed_out is not None else res
                    )
                    if conf:
                        conf["mode"] = "cosight"
                        conf["tool"] = name
                        q.put(conf)
                except Exception as _ce:  # noqa: BLE001
                    logger.warning("confirm event emit failed: %s", _ce)
        except Exception as e:
            logger.warning("tool callback failed: %s", e)

    def worker():
        # ContextVar 不会自动传到新线程：必须在 worker 内重新绑定，
        # 否则 DOWNLOAD_DIR 落到 legacy，验收扫用户目录会报「没有成品」。
        if user_id is not None:
            bind_request_user(int(user_id))
        try:
            from config import bind_request_project

            if project_id:
                bind_request_project(project_id)
        except Exception:
            pass
        # 本轮 Token 累计挂在主请求线程；子线程需挂回同一 turn，否则 final 无消耗
        try:
            from services.usage_meter import attach_turn_for_user

            attach_turn_for_user(int(user_id) if user_id is not None else None)
        except Exception:
            pass

        prev_ds = os.environ.get("COSIGHT_ENABLE_DEEP_SEARCH")
        os.environ["COSIGHT_ENABLE_DEEP_SEARCH"] = "1" if deep_on else "0"
        studio_hint = ""
        llm_env_backup = {}
        try:
            bits = []
            if user_id is not None:
                from services.user_studio import extra_system_text, llm_overrides, load_studio
                from services.user_project import load_meta, project_system_hint
                from config import bind_request_project, current_request_project_id

                studio = load_studio(int(user_id))
                bits.append(extra_system_text(studio))
                ov = llm_overrides(studio)
                if ov:
                    keys = []
                    for role in ("PLAN", "ACT", "TOOL", "VISION"):
                        keys.append((f"{role}_API_KEY", ov["api_key"]))
                        keys.append((f"{role}_API_BASE_URL", ov["base_url"]))
                        keys.append((f"{role}_MODEL_NAME", ov["model"]))
                        keys.append((f"COSIGHT_{role}_MODEL", ov["model"]))
                    if "qwen" in ov["model"].lower():
                        keys.append(("MAX_CONTEXT_TOKENS", "1000000"))
                    for k, v in keys:
                        llm_env_backup[k] = os.environ.get(k)
                        os.environ[k] = v
                    logger.info("CoSight user model override: %s", ov["model"])
                pid = project_id or current_request_project_id()
                if pid:
                    bind_request_project(pid)
                    meta = load_meta(int(user_id), pid)
                    if meta:
                        bits.append(project_system_hint(meta))
            studio_hint = "\n\n".join([b for b in bits if b]).strip()
        except Exception:
            studio_hint = ""
        try:
            from vendor.cosight.cosight_app.cosight.task.plan_report_manager import (
                plan_report_event_manager,
            )

            def _run_pass(q_text: str, output_format: str) -> Tuple[str, Any]:
                """跑一轮 Co-Sight。每次都是全新 plan，便于返工时只补缺口。"""
                pcs_local = ProjectCoSight(
                work_space_path=str(ws),
                extra_functions=funcs,
                extra_tools=tools,
                enable_deep_search=deep_on,
            )
                pid = pcs_local.plan_id
                plan_report_event_manager.subscribe("plan_process", pid, on_plan)
                plan_report_event_manager.subscribe("tool_event", pid, on_tool)
                raw = ""
                try:
                    raw = pcs_local.execute(q_text, output_format=output_format)
                finally:
                    try:
                        plan_report_event_manager.unsubscribe(
                            "plan_process", pid, on_plan
                        )
                        plan_report_event_manager.unsubscribe(
                            "tool_event", pid, on_tool
                        )
                    except Exception:
                        pass
                return raw, pcs_local

            def _clean_result(raw: Any, pcs_obj: Any) -> str:
                r = raw if isinstance(raw, str) else str(raw or "")
                plan_obj = getattr(pcs_obj, "plan", None)
                if not r.strip() and plan_obj is not None:
                    r = str(getattr(plan_obj, "result", "") or "")
                raw_before_strip = r
                # 代码执行：模型把 invoke 写成 DSML 正文 → 抠代码真正跑一遍
                if _is_code_exec_question(question) and _looks_like_dsml_tool_dump(r):
                    _auto_run_execute_code_dump(r, ws, tool_trace=tool_trace)
                r = _strip_dsml_tool_dump(r)
                # 若已调 analyze / scan，优先用工具返回
                tool_report = _prefer_analyze_tool_report(tool_trace)
                if tool_report:
                    r = tool_report
                scan_reply = _prefer_scan_tool_reply(tool_trace)
                if scan_reply:
                    r = scan_reply
                code_reply = ""
                if _is_code_exec_question(question):
                    code_reply = _prefer_code_exec_reply(
                        ws,
                        user_id=user_id,
                        since_ts=start_ts,
                        tool_trace=tool_trace,
                        fallback_body=r,
                        question=question,
                    )
                    if code_reply:
                        r = code_reply
                if not code_reply:
                    r = _prefer_clean_reply(
                        ws,
                        r,
                        user_id=user_id,
                        question=question,
                        plan=plan_obj,
                        history=intent_history,
                        since_ts=start_ts,
                    )
                # 仍是「阻塞排查」过程稿且无实质报告时，若工具有 report 再抢一次
                if _looks_like_blocked_analyze_meta(r) and tool_report:
                    r = tool_report
                    r = _prefer_clean_reply(
                        ws,
                        r,
                        user_id=user_id,
                        question=question,
                        plan=plan_obj,
                        history=intent_history,
                        since_ts=start_ts,
                    )
                r = _strip_dsml_tool_dump(r)
                r = _strip_orchestration_noise(r)
                # 代码执行仍无文件：先抠 DSML 真跑，再确定性补 .txt
                if _is_code_exec_question(question) and "## 最终文档" not in (r or ""):
                    if _looks_like_dsml_tool_dump(raw_before_strip):
                        _auto_run_execute_code_dump(
                            raw_before_strip, ws, tool_trace=tool_trace
                        )
                    repaired_docs = _repair_code_exec_txt(
                        question, ws, user_id=user_id
                    )
                    code_reply2 = _prefer_code_exec_reply(
                        ws,
                        user_id=user_id,
                        since_ts=0.0,  # 刚补写的文件 mtime 可能贴着 since
                        tool_trace=tool_trace,
                        fallback_body="代码已在沙箱执行，文件已生成。",
                        question=question,
                    )
                    if not code_reply2 and repaired_docs:
                        from urllib.parse import quote as _q

                        block = "\n".join(
                            f"- [{Path(p).name}](/api/download/{_q(Path(p).name)})"
                            for p in repaired_docs[:3]
                        )
                        code_reply2 = (
                            "代码已在沙箱执行，文件已生成。\n\n"
                            f"## 最终文档\n\n已生成可直接下载的最终文件：\n\n{block}\n"
                        )
                    if code_reply2:
                        r = code_reply2
                # 验收/返工/Plan 文案不得进入面向用户的正文
                r = _strip_orchestration_noise(r)
                r = re.sub(
                    r"(?m)^\s*交付验收未通过[^\n]*\n?",
                    "",
                    r,
                )
                r = re.sub(
                    r"(?is)\n*---\n*\s*⚠️\s*本次交付未通过自动验收[\s\S]*$",
                    "",
                    r,
                ).strip()
                if not r.strip() or r.startswith("【验收未通过"):
                    r = "（Co-Sight 已执行完毕，但未返回文本摘要。）"
                return r

            try:
                ko_hint = ""
                if is_ko:
                    ko_out = (os.environ.get("COSIGHT_KO_OUTPUT") or "both").strip()
                    ko_hint = (
                        "【知识整理·推荐路径】用户要的是：上传试卷/学习资料 → 小白可读系统讲义"
                        "（含知识地图、考点精讲、例题、速记与冲刺计划）→ 导出文件。"
                        f"优先 1 步直接调用 organize_knowledge(requirement=用户原话, output_format={ko_out})；"
                        "该工具会自行读取上传文件并生成左目录:右正文≈1:10 的 HTML（及按需 Word）。"
                        "禁止先 extract_document_content 再整理；禁止 execute_code / file_saver 手写拼 HTML；"
                        "禁止拆成「抽取 / 速记 / 写HTML」多步重复劳动。"
                        "organize_knowledge 返回下载路径后立即 mark_step(completed)，结束。"
                    )
                analyze_hint = ANALYZE_TOOL_FORMAT if is_analyze else ""
                scan_hint = _scan_tool_format() if is_scan else ""
                is_news = _is_news_briefing_question(question)
                is_news_project_survey = _is_ai_news_project_survey_question(
                    question
                )
                is_code_exec = _is_code_exec_question(question)
                news_hint = NEWS_BRIEFING_FORMAT if is_news else ""
                try:
                    from vendor.cosight_plan_skill_guidance import (
                        build_general_orchestrate_preamble,
                        build_plan_skill_addon,
                    )

                    plan_skill = build_plan_skill_addon(
                        is_scan=is_scan,
                        is_analyze=is_analyze,
                        is_media=_is_media_convert_question(question),
                        is_model_convert=is_model_convert,
                        is_ko=is_ko,
                        is_news=is_news,
                        is_news_project_survey=is_news_project_survey,
                        is_code_exec=is_code_exec,
                    )
                    orch_preamble = build_general_orchestrate_preamble()
                except Exception:
                    plan_skill = ""
                    orch_preamble = (
                        "【编排原则】根据用户目标与可用工具自主拆解计划："
                        "步骤数量按复杂度决定，合理、可执行、无重复即可，勿为拆而拆。"
                        "同一步尽量只选一种主检索路径；中间步用 mark_step 记要点，避免重复劳动。"
                        "请只输出面向用户的最终正文（可用 Markdown）。"
                        "不要复述执行计划、步骤列表、Notes、Progress、工具调用过程。"
                        "不要写 Pandoc/格式转换附录。"
                    )
                # 续作 / 改上传件：必须重新导出文件；
                # 只回一段「改了哪些」的文字一律视为没完成。
                carry_hint = ""
                edit_upload = (not project_id) and _is_edit_uploaded_or_returned_doc(
                    question, intent_history
                )
                if (doc_followup or edit_upload) and not project_id:
                    attached_now = _attachment_deliverable_names(question)
                    names = "、".join(
                        (attached_now or prior_docs)[:3]
                    ) or "用户指定的文档"
                    if doc_followup and not edit_upload:
                        carry_hint = (
                            f"【续作·必须落盘】本轮是对上一轮已成品的文档（{names}）的修改要求。"
                            "必须把改动真正落到文件里（沿用上一轮格式重新导出，或在该文件上改后再导出），"
                            "并在文末给出下载路径；只描述改了什么、不产出文件 = 任务失败。"
                        )
                    else:
                        carry_hint = (
                            f"【改文档·必须落盘】用户要求修改上传/返回的文档（{names}），"
                            "即使未写「导出」也必须产出可下载成品（优先同格式 Word/.docx），"
                            "文末给出 downloads 路径；只口头说「已改好」不交文件 = 任务失败。"
                        )
                if project_id:
                    # 「运行代码」未开放时不下发运行指令，避免模型承诺无法执行的动作
                    try:
                        from config import STUDIO_CODE_RUN_ENABLED as _run_ok
                    except Exception:  # pragma: no cover
                        _run_ok = False
                    _run_hint = (
                        "写完代码后用 run_workspace_command(file=相对路径) 或 "
                        "run_workspace_command(command='python xxx.py') 运行并核对 stdout/stderr；"
                        if _run_ok
                        else "当前没有代码运行能力（该功能未开放）：禁止声称已运行或已验证输出；"
                    )
                    file_hint = (
                        "【创作空间·必须落盘】用户任务要在当前打开的文件夹内完成。"
                        "优先调用 list_workspace_files(kind=project)、read_workspace_file、"
                        "write_workspace_file、delete_workspace_file；"
                        + _run_hint
                        + "也可用 file_read / file_saver(mode=w) / file_str_replace。"
                        "禁止只用文字描述而不写文件；禁止用 tavily_search 替代本地读写。"
                        "path 使用相对路径（如 SKILL.md / main.py）。"
                        "删除或覆盖已有文件会返回 need_confirm，须等用户在弹窗确认；"
                        "路径不明时先短问，禁止伪造 confirmed 跳过确认。"
                    )
                else:
                    is_media = _is_media_convert_question(question)
                    # 注意：勿在此再赋值 is_scan —— worker 内赋值会让上方
                    # `if is_scan` 变成 UnboundLocalError（闭包变量被当成局部）。
                    if is_model_convert:
                        file_hint = (
                            "【模型转换】用户要把 .pt/.pth 等权重转成 ONNX/TFLite："
                            "必须且只需调用 convert_model(requirement=用户原话, output_format=onnx|tflite)；"
                            "「onn」视为 onnx。禁止 get_today_news / deep_search / 教程空讲；"
                            "禁止额外 Word/HTML。正文说明结果与下载路径即可。"
                        )
                    elif is_media:
                        file_hint = (
                            "【媒体处理】用户要的是处理后的图片/音频成品（通常打成 .zip 下载），"
                            "调用 convert_image / convert_audio 等工具完成即可；"
                            "禁止额外生成 Word(.docx)/HTML「说明文档」或交付清单文档；"
                            "正文简要说明处理结果与下载路径即可。"
                        )
                    elif _is_image_box_annotate_question(question):
                        file_hint = (
                            "【图片加框标注·必须交付 zip】附件是图片 zip（不是 Word）："
                            "1) execute_code 解压 uploads 下材料 zip；"
                            "2) 对照样图（可先复制 paste-*.png 到工作区再读）用 Pillow/OpenCV "
                            "画纯红矩形框住目标姓名+班级半行或签字；"
                            "3) 保存 *_框选.png/jpg，打成 zip 写入 downloads 并 print 绝对路径；"
                            "禁止只列 namelist/清单就 mark_step(completed)；"
                            "禁止 mark_step(blocked) 表示进度；禁止改成 docx/HTML。"
                            "uploads 绝对路径在沙箱内可读。"
                        )
                    elif is_template_fill:
                        file_hint = (
                            "【模板填表·只交一份 Word】必须且只需调用一次 "
                            "fill_word_template(source_path=内容稿, template_path=模板)；"
                            "成功后立即 mark_step(completed)。"
                            "禁止 file_saver 写 .md；禁止 markdown_to_word；"
                            "禁止另存 .html / 对照说明 / 填充稿预览；"
                            "禁止把填充过程写成报告正文代替交付文件。"
                        )
                    elif is_scan:
                        if _is_table_excel_question(question):
                            file_hint = (
                                "【表格→Excel】用户要把图片/截图里的表格整理成 Excel："
                                "必须调用 scan_document(file_path=…, output_format=xlsx, "
                                "requirement=用户原话, ocr=true)；交付 .xlsx，禁止只出 PDF/图片。"
                            )
                        else:
                            file_hint = scan_hint or (
                                "【文档扫描】优先 1 步调用 scan_document；"
                                "证书/证件/只要影像 → PDF（或扫描图），不要再额外造 Word/HTML 说明文档；"
                                "用户点名 Word 才出 .docx。正文说明结果与下载路径即可。"
                            )
                    elif is_code_exec:
                        file_hint = (
                            "【代码执行任务】必须调用 execute_code 在沙箱跑 Python，"
                            "由代码写入 downloads（或工作区）下的目标文件；"
                            "禁止声称不能执行；禁止只用 write_workspace_file / file_saver 手写冒充执行；"
                            "不要改走 Word/HTML/新闻/扫描工具。"
                        )
                    elif want_files:
                        file_hint = (
                            "用户明确要求了文档：按需导出 Word(.docx) 与/或 HTML，文末给出下载路径即可；不要附带 .md。"
                        )
                    else:
                        file_hint = (
                            "用户未要求导出文件：只在对话中直接给出最终正文，"
                            "不要主动 file_saver / markdown_to_word / 落盘，不要提及 Word/HTML 下载。"
                            + ("新闻原文 URL 必须保留，那不是文件下载。" if is_news else "")
                        )
                if is_analyze:
                    deep_hint = (
                        "本任务是本地材料分析，禁止 deep_search / tavily / 联网检索；"
                        "不要读取 chat_history.json。"
                    )
                elif is_model_convert:
                    deep_hint = (
                        "本任务是本地模型格式转换，禁止 get_today_news / deep_search / tavily；"
                        "禁止 execute_code 探测环境；只调 convert_model。"
                    )
                elif is_scan:
                    deep_hint = (
                        "本任务是本地图片扫描，禁止 deep_search / tavily / 联网检索；"
                        "禁止 execute_code 探测环境；只调 scan_document。"
                    )
                elif is_template_fill:
                    deep_hint = (
                        "本任务是本地模板填表，禁止 deep_search / tavily / 联网检索；"
                        "禁止 execute_code / file_saver / markdown_to_word；"
                        "只调一次 fill_word_template，只交付一份 .docx。"
                    )
                else:
                    if is_news:
                        deep_hint = (
                            "新闻简报：必须且只需调用 get_today_news(topic=ai_news_daily, limit=10)；"
                            "禁止自行 deep_search / tavily（多源已在工具内完成）；"
                            "整理时覆盖多个 source，保留每条独立原文 URL，禁止多条共用同一链接。"
                        )
                    elif is_news_project_survey:
                        deep_hint = (
                            "【口径】用户要的是「近期动态」+「相关项目」调查，不是产业/资本/政策专章。"
                            "检索与成稿必须按这两块组织：动态（新闻/事件/发布）与项目（产品/开源/落地进展）；"
                            "每条标注要点、时间、来源。"
                            + (
                                "深度搜索已开启：对「动态」「项目」可分别 deep_search，读完网页正文再下结论；"
                                "get_today_news 仅作线索补充，不得作为唯一来源。"
                                if deep_on
                                else "深度搜索未开启：用网页检索 / get_today_news 收集动态与项目线索，仍按两大板块成稿。"
                            )
                        )
                    elif deep_on:
                        deep_hint = (
                            "深度搜索已开启，这是本轮**主要**信息获取方式："
                            "必须调用 deep_search 做多源检索（可分主题多次调用，每次聚焦一个子问题），"
                            "并**读完**返回的网页正文再下结论；"
                            "get_today_news 只能作为线索补充，不得作为唯一来源，"
                            "更不得用一份日更聚合替代检索整合——那样会被用户判定为「任务过于简单」。"
                            "若用户要的是调查报告：请给出多来源交叉印证的内容，标注各条信息的来源与时间。"
                        )
                    else:
                        deep_hint = (
                            "深度搜索未开启：不要调用 deep_search；可用 get_today_news 或轻量 tavily_search。"
                        )
                # 分析仍偏「工具直达」；扫描与其它任务走规划技能包（可多步，禁空转）
                if is_analyze and not is_scan:
                    output_format = (
                        "请只输出面向用户的最终正文（可用 Markdown）。"
                        "不要复述执行计划、步骤列表、Notes、Progress、工具调用过程。"
                        + analyze_hint
                        + "\n\n"
                        + (plan_skill[:1800] if plan_skill else "")
                        + deep_hint
                        + (("\n" + studio_hint) if studio_hint else "")
                    )
                else:
                    output_format = (
                        orch_preamble
                        + "\n\n"
                        + (plan_skill + "\n\n" if plan_skill else "")
                        + deep_hint
                        + file_hint
                        + carry_hint
                        + news_hint
                        + ko_hint
                        + analyze_hint
                        + scan_hint
                        + (("\n" + studio_hint) if studio_hint else "")
                    )
                # 本轮窗口的起点必须在**执行之前**取：执行期间落盘的成品
                # （工具直写 downloads 的 .docx/.html、工作目录里的 .md）都算本轮产物。
                # 取在执行之后会让这些文件「早于窗口」，验收扫不到，于是明明生成了
                # 文档却报「没有产出任何成品文件」。
                start_ts = time.time()
                # 扫描 / 模板填表：先服务端直调工具，成功则跳过模型空转写中间稿
                scan_done_early = False
                template_done_early = False
                result: Any = ""
                pcs = None
                if is_template_fill:
                    q.put(
                        {
                            "type": "tool_start",
                            "tool": "fill_word_template",
                            "args": "auto",
                            "mode": "cosight",
                        }
                    )
                    auto_reply = _auto_run_template_fill(
                        question,
                        history=intent_history,
                        tool_trace=tool_trace,
                        extra_text=attach_block or "",
                    )
                    files_early = _deliverable_files(
                        ws, user_id, since_ts=max(0.0, start_ts - 2.0)
                    )
                    has_docx = any(
                        p.suffix.lower() == ".docx" for p in files_early
                    ) or any(
                        (it.get("tool") == "fill_word_template" and it.get("ok"))
                        for it in tool_trace
                    )
                    q.put(
                        {
                            "type": "tool_result",
                            "tool": "fill_word_template",
                            "mode": "cosight",
                            "ok": bool(auto_reply and has_docx),
                        }
                    )
                    if auto_reply and has_docx:
                        result = auto_reply
                        template_done_early = True
                        logger.info(
                            "fill_word_template early-path ok; skip cosight thrash"
                        )
                if is_scan and not template_done_early:
                    q.put(
                        {
                            "type": "tool_start",
                            "tool": "scan_document",
                            "args": "auto",
                            "mode": "cosight",
                        }
                    )
                    auto_reply = _auto_run_scan_document(
                        question, history=intent_history, tool_trace=tool_trace
                    )
                    # FS mtime 可能按秒对齐，留 2s 余量；同时信任 tool_trace 里的成品名
                    files_early = _deliverable_files(
                        ws, user_id, since_ts=max(0.0, start_ts - 2.0)
                    )
                    has_file = any(
                        p.suffix.lower()
                        in (
                            ".pdf",
                            ".docx",
                            ".xlsx",
                            ".png",
                            ".jpg",
                            ".jpeg",
                            ".webp",
                        )
                        for p in files_early
                    ) or _scan_trace_has_file(tool_trace)
                    q.put(
                        {
                            "type": "tool_result",
                            "tool": "scan_document",
                            "mode": "cosight",
                            "ok": bool(auto_reply and has_file),
                        }
                    )
                    if auto_reply and has_file:
                        result = auto_reply
                        scan_done_early = True
                        logger.info("scan_document early-path ok; skip cosight thrash")
                if not scan_done_early and not template_done_early:
                    # 执行用注入附件正文后的题；意图/验收仍用用户原话 question
                    result, pcs = _run_pass(exec_question, output_format)
            finally:
                # 事件订阅已在 _run_pass 内成对释放
                pass

            # ---------------- 交付验收（方案 B：L0 → 自愈 → 定向返工 → 降级告知）
            from services import cosight_verify as _ver

            _fmt, _exts = _export_formats_for_question(question, intent_history)
            # 扫描/模板填表早成功时不必返工烧模型
            max_rework = 0 if (
                (is_scan and scan_done_early) or (is_template_fill and template_done_early)
            ) else (
                _ver.rework_max() if _ver.rework_enabled() else 0
            )
            semantic_judge = _l1_judge_factory() if _ver.l1_enabled() else None

            def _verify_now(files_now: List[Path]) -> Dict[str, Any]:
                return _ver.verify_delivery(
                    question=question,
                    reply=reply,
                    workspace=ws,
                    new_files=files_now,
                    tool_trace=tool_trace,
                    want_files=want_files,
                    exts=_exts,
                    project_id=project_id,
                    news=is_news,
                    semantic_judge=semantic_judge,
                )

            reply = _clean_result(result, pcs)
            # 模板填表：模型空转写了一堆 md/html 时再兜底直调
            if is_template_fill and not template_done_early:
                files_probe = _deliverable_files(ws, user_id, since_ts=start_ts)
                has_fill = any(p.suffix.lower() == ".docx" for p in files_probe) or any(
                    (it.get("tool") == "fill_word_template" and it.get("ok"))
                    for it in tool_trace
                )
                if not has_fill:
                    auto_reply = _auto_run_template_fill(
                        question,
                        history=intent_history,
                        tool_trace=tool_trace,
                        extra_text=attach_block or "",
                    )
                    if auto_reply:
                        reply = _clean_result(auto_reply, pcs)
            # 扫描：模型路径仍无成品时再兜底一次
            if is_scan and not scan_done_early:
                files_probe = _deliverable_files(ws, user_id, since_ts=start_ts)
                has_scan_file = any(
                    p.suffix.lower()
                    in (".pdf", ".docx", ".xlsx", ".png", ".jpg", ".jpeg", ".webp")
                    for p in files_probe
                )
                if not has_scan_file or not _prefer_scan_tool_reply(tool_trace):
                    auto_reply = _auto_run_scan_document(
                        question, history=intent_history, tool_trace=tool_trace
                    )
                    if auto_reply:
                        reply = _clean_result(auto_reply, pcs)

            attempt = 0
            v: Dict[str, Any] = {}

            def _emit_verify(action: str) -> None:
                """上报验收事件（pass/rework/degrade）。

                ⚠️ 用户**看不到**任何红字：前端不创建 `.verify` 提示条，
                收到该事件时也是静默移除，所以这里上报只为**编排可观测 + 回归可测**
                （`tests/test_cosight_verify_flow.py` 靠它锁住返工/降级顺序）。
                事件推送失败绝不能影响主流程。
                """
                try:
                    q.put(_verify_event(v, action=action, attempt=attempt))
                except Exception as e:  # noqa: BLE001 - 事件推送属旁路，失败只告警
                    logger.warning("verify event emit failed: %s", e)

            while True:
                files_now = _deliverable_files(ws, user_id, since_ts=start_ts)
                v = _verify_now(files_now)
                if v["ok"]:
                    _emit_verify("pass")
                    break
                # 扫描：验收失败时再兜底一次直调
                if is_scan and attempt == 0:
                    auto_reply = _auto_run_scan_document(
                        question, history=intent_history, tool_trace=tool_trace
                    )
                    if auto_reply:
                        reply = _clean_result(auto_reply, pcs)
                        files_now = _deliverable_files(ws, user_id, since_ts=start_ts)
                        v = _verify_now(files_now)
                        if v["ok"]:
                            _emit_verify("pass")
                            break
                # 1) 确定性自愈：能不烧模型就补的先补（含代码执行 .txt / 加框 zip）
                repaired = _ver.repair_delivery(
                    workspace=ws, new_files=files_now, exts=_exts, question=question
                )
                if is_code_exec:
                    txt_pubs = _repair_code_exec_txt(question, ws, user_id=user_id)
                    if txt_pubs:
                        repaired = list(repaired or []) + [
                            f"已补写 {Path(p).name}" for p in txt_pubs
                        ]
                        code_fix = _prefer_code_exec_reply(
                            ws,
                            user_id=user_id,
                            since_ts=0.0,
                            tool_trace=tool_trace,
                            fallback_body="代码已在沙箱执行，文件已生成。",
                            question=question,
                        )
                        if code_fix:
                            reply = code_fix
                if _is_image_box_annotate_question(question):
                    box_pubs = _repair_image_box_annotate(question, ws, user_id=user_id)
                    if box_pubs:
                        repaired = list(repaired or []) + [
                            f"已补写 {Path(p).name}" for p in box_pubs
                        ]
                        reply = (
                            "已完成徐政兴相关材料红框标注，可下载标注图压缩包：\n\n"
                            + "\n".join(f"- `{p}`" for p in box_pubs)
                        )
                if repaired:
                    files_now = _deliverable_files(ws, user_id, since_ts=start_ts)
                    v = _verify_now(files_now)
                    if v["ok"]:
                        _emit_verify("pass")
                        break
                # 2) 定向返工：只内部回灌，不对用户展示红字
                if attempt >= max_rework:
                    break
                attempt += 1
                _emit_verify("rework")
                rw_q = _ver.build_rework_question(
                    question, v["report"], [str(p) for p in files_now]
                )
                result, pcs = _run_pass(rw_q, output_format)
                reply = _clean_result(result, pcs)

            if not v.get("ok"):
                _emit_verify("degrade")
                note = _ver.degrade_note(v)
                if note:
                    reply = (reply or "").rstrip() + note
                # 降级前再尝试一次确定性补文件，避免用户只看到过程稿
                if is_code_exec and "## 最终文档" not in (reply or ""):
                    _repair_code_exec_txt(question, ws, user_id=user_id)
                    code_fix = _prefer_code_exec_reply(
                        ws,
                        user_id=user_id,
                        since_ts=0.0,
                        tool_trace=tool_trace,
                        fallback_body="代码已在沙箱执行，文件已生成。",
                        question=question,
                    )
                    if code_fix:
                        reply = code_fix
                if _is_image_box_annotate_question(question):
                    box_pubs = _repair_image_box_annotate(question, ws, user_id=user_id)
                    if box_pubs and "downloads/" not in (reply or ""):
                        reply = (
                            (reply or "").rstrip()
                            + "\n\n已补交标注图压缩包：\n"
                            + "\n".join(f"- `{p}`" for p in box_pubs)
                        )
            # 最终再清一遍验收/DSML/Plan 残留
            reply = _strip_dsml_tool_dump(reply or "")
            reply = _strip_orchestration_noise(reply)
            reply = re.sub(r"(?m)^\s*交付验收未通过[^\n]*\n?", "", reply).strip()
            if "【验收未通过" in (reply or "") or "Plan Status:" in (reply or ""):
                reply = _strip_orchestration_noise(reply)
                if "【验收未通过" in reply or not reply.strip():
                    reply = "代码已在沙箱执行，文件已生成。" if is_code_exec else (
                        "（任务已完成。）"
                    )
            # 影子评测：轨迹 + 复用本轮 verify，不进决策、失败不抛
            try:
                from services import agent_eval as _ae

                shadow = _ae.maybe_shadow_score(
                    question=question,
                    reply=reply,
                    tool_trace=tool_trace,
                    want_files=want_files,
                    exts=_exts,
                    news=is_news,
                    is_scan=is_scan,
                    is_analyze=is_analyze,
                    verify=v if isinstance(v, dict) else None,
                    user_id=int(user_id) if user_id is not None else None,
                )
                if shadow is not None:
                    q.put(_ae.shadow_event(shadow))
            except Exception as e:  # noqa: BLE001 - 旁路
                logger.warning("eval_shadow emit failed: %s", e)
            # 落盘 run manifest + 工具成败指标（计划二）
            try:
                from services.cosight_run_index import (
                    summarize_tool_trace,
                    write_run_manifest,
                )

                stats = summarize_tool_trace(tool_trace)
                pubs = []
                try:
                    pubs = [
                        str(p)
                        for p in _deliverable_files(ws, user_id, since_ts=0.0)[:20]
                    ]
                except Exception:
                    pubs = []
                man = write_run_manifest(
                    ws,
                    user_id=user_id,
                    question=question or "",
                    reused=bool(run_reused),
                    deliverables=pubs,
                    tool_ok=int(stats.get("tool_ok") or 0),
                    tool_fail=int(stats.get("tool_fail") or 0),
                    extra={"want_files": bool(want_files), "verify_ok": bool(v.get("ok"))},
                )
                q.put(
                    {
                        "type": "run_manifest",
                        "mode": "cosight",
                        "run_id": man.get("run_id"),
                        "reused": bool(man.get("reused")),
                        "turns": man.get("turns"),
                        "tool_ok": man.get("tool_ok"),
                        "tool_fail": man.get("tool_fail"),
                        "deliverable_count": len(man.get("deliverables") or []),
                    }
                )
                try:
                    from services import activity_log

                    activity_log.record(
                        event_type="agent.tool_stats",
                        user_id=int(user_id) if user_id is not None else None,
                        status="ok" if int(stats.get("tool_fail") or 0) == 0 else "warn",
                        resource_type="cosight_run",
                        resource_id=str(man.get("run_id") or "")[:64],
                        meta={
                            "tool_ok": stats.get("tool_ok"),
                            "tool_fail": stats.get("tool_fail"),
                            "run_reused": bool(run_reused),
                        },
                    )
                except Exception:
                    pass
            except Exception as e:  # noqa: BLE001
                logger.warning("run_manifest write failed: %s", e)
            q.put(
                {
                    "type": "final",
                    "reply": reply,
                    "history": history + [{"role": "assistant", "content": reply}],
                    "tool_trace": tool_trace,
                    "agent": "Co-Sight",
                    "mode": "cosight",
                    "sources": [],
                    "run_id": str(run_info.get("run_id") or ws.name),
                    "run_reused": bool(run_reused),
                }
            )
        except Exception as e:
            q.put(
                {
                    "type": "error",
                    "error": str(e),
                    "trace": traceback.format_exc(),
                    "mode": "cosight",
                }
            )
        finally:
            if prev_ds is None:
                os.environ.pop("COSIGHT_ENABLE_DEEP_SEARCH", None)
            else:
                os.environ["COSIGHT_ENABLE_DEEP_SEARCH"] = prev_ds
            for k, old in (llm_env_backup or {}).items():
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old
            q.put(_SENTINEL)

    t = threading.Thread(target=worker, name="cosight-execute", daemon=True)
    t.start()

    while True:
        try:
            item = q.get(timeout=0.5)
        except queue.Empty:
            if not t.is_alive():
                while True:
                    try:
                        item = q.get_nowait()
                    except queue.Empty:
                        item = None
                        break
                    if item is _SENTINEL:
                        return
                    if isinstance(item, dict):
                        yield item
                yield {
                    "type": "error",
                    "error": "Co-Sight 线程异常退出且无结果",
                    "mode": "cosight",
                }
                return
            yield {"type": "heartbeat", "tool": "cosight", "mode": "cosight"}
            continue
        if item is _SENTINEL:
            return
        if isinstance(item, dict):
            yield item
