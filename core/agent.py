"""智能体核心：Function Calling + 流式输出 + 回复规范化（对话默认注入知识库检索）"""
from __future__ import annotations

import contextvars
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional

from openai import OpenAI

from config import (
    AGENT_NAME,
    DASHSCOPE_API_KEY,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_TEMPERATURE,
    LLM_TIMEOUT,
    MAX_TOOL_ROUNDS,
    bind_request_user,
    current_request_user_id,
)
from core.prompts import system_prompt
from core.registry import ToolRegistry

logger = logging.getLogger(__name__)
from services import kb_tutor
from services.llm_retry import call_with_retry, friendly_llm_error

# 产出可下载文件的工具：成功后直接规范回复，避免模型写空代码块
_DOWNLOAD_TOOLS = frozenset(
    {
        "make_image_dataset",
        "split_dataset",
        "convert_image",
        "generate_image",
        "scan_document",
        "convert_audio",
        "convert_model",
        "make_batch_zip",
        "merge_word_docs",
        "fill_word_template",
        "export_word_pdf",
        "process_text",
        "get_today_news",
        "check_dataset_task",
    }
)

# 同轮多工具时优先交付终态文档，避免 fill 后再被 process_text 盖成 .md
_TERMINAL_DOC_PRIORITY = (
    "fill_word_template",
    "merge_word_docs",
    "export_word_pdf",
    "organize_knowledge",
)


def _parse_tool_args(raw: Any) -> Dict[str, Any]:
    try:
        if isinstance(raw, str):
            return json.loads(raw) if raw.strip() else {}
        return dict(raw or {})
    except Exception:
        return {}


def _tool_result_dict(raw: Any) -> Dict[str, Any]:
    try:
        if isinstance(raw, str):
            return json.loads(raw) if raw.strip() else {}
        return dict(raw or {})
    except Exception:
        return {}


def _download_filename(data: Dict[str, Any]) -> str:
    fname = (data.get("filename") or "").strip()
    if not fname and data.get("download_path"):
        fname = Path(str(data["download_path"])).name
    return fname


def _pick_download_tool_result(
    tool_trace: List[Dict[str, Any]], n_calls: int
) -> Optional[tuple]:
    """
    从本轮工具结果中选出应直接交付的下载产物。
    优先 fill_word_template 等终态文档工具，避免同轮 process_text 输出 .md 抢答。
    """
    if n_calls <= 0 or not tool_trace:
        return None
    recent = tool_trace[-n_calls:]

    def _ok_download(tr: Dict[str, Any]) -> Optional[tuple]:
        data = _tool_result_dict(tr.get("result"))
        if data.get("ok") is False and data.get("error"):
            return None
        fname = _download_filename(data)
        if not fname:
            return None
        return tr, data

    for prefer in _TERMINAL_DOC_PRIORITY:
        for tr in recent:
            if (tr.get("tool") or "") != prefer:
                continue
            hit = _ok_download(tr)
            if hit:
                return hit

    # 单工具：任意下载类成功即可
    if n_calls == 1:
        tr = recent[0]
        if (tr.get("tool") or "") in _DOWNLOAD_TOOLS:
            return _ok_download(tr)

    # 多轮 convert_audio / convert_image：聚合全部成功产物，避免只挂一个、其余「没有产物」
    media_hits: List[tuple] = []
    for tr in recent:
        tname = tr.get("tool") or ""
        if tname not in ("convert_audio", "convert_image"):
            continue
        hit = _ok_download(tr)
        if hit:
            media_hits.append(hit)
    if len(media_hits) >= 2:
        # 用首条做壳，把其余文件名塞进 downloads 列表供回复拼装
        tr0, data0 = media_hits[0]
        merged = dict(data0)
        downloads: List[Dict[str, Any]] = []
        seen: set = set()
        for _tr, data in media_hits:
            fn = _download_filename(data)
            if not fn or fn in seen:
                continue
            seen.add(fn)
            downloads.append(
                {
                    "filename": fn,
                    "size_bytes": data.get("size_bytes") or data.get("size") or 0,
                }
            )
        if downloads:
            merged["downloads"] = downloads
            merged["filename"] = downloads[0]["filename"]
            return tr0, merged

    # 多工具：若存在成功的 .docx/.pdf，优先于 .md
    docx_hit = None
    md_hit = None
    for tr in recent:
        tname = tr.get("tool") or ""
        if tname not in _DOWNLOAD_TOOLS:
            continue
        hit = _ok_download(tr)
        if not hit:
            continue
        _, data = hit
        fname = _download_filename(data).lower()
        if fname.endswith((".docx", ".pdf", ".zip")):
            docx_hit = hit
            break
        if fname.endswith((".md", ".txt")) and md_hit is None:
            md_hit = hit
    return docx_hit or (md_hit if n_calls == 1 else None)


def _size_label(data: Dict[str, Any]) -> str:
    size_b = int(data.get("size_bytes") or data.get("size") or 0)
    if size_b <= 0:
        return "—"
    if size_b < 1024:
        return f"{size_b} B"
    if size_b < 1048576:
        return f"{size_b / 1024:.1f} KB"
    return f"{size_b / 1048576:.2f} MB"


def _build_download_reply(tname: str, data: Dict[str, Any], args: Dict[str, Any]) -> str:
    """生成带完整下载路径的干净 Markdown，供前端 linkify 成按钮。

    出口统一过一遍 `normalize_answer`：部分分支会把模型产出的长正文（摘要、简报、
    处理后的文稿）直接拼进来，那些文本同样会有裸目录树 / 围栏内嵌围栏 / 正文夹带
    下载路径的问题，规范化必须发生在**贴给用户之前**。
    """
    return kb_tutor.normalize_answer(_build_download_reply_raw(tname, data, args))


def _build_download_reply_raw(
    tname: str, data: Dict[str, Any], args: Dict[str, Any]
) -> str:
    """`_build_download_reply` 的未规范化实现（保持纯字符串拼装，便于单测）。"""
    fname = _download_filename(data)
    size_txt = _size_label(data)
    path_line = f"- 下载路径：`workspace/downloads/{fname}`"
    file_lines = [
        f"- 输出文件：`{fname}`",
        f"- 文件大小：约 {size_txt}",
        path_line,
    ]

    if tname == "make_image_dataset" or tname == "check_dataset_task":
        q = (args.get("query") or data.get("query") or "").strip() or "—"
        cnt = args.get("count") or data.get("count") or "—"
        return (
            "数据集已制作完成！\n\n"
            f"- 关键词：{q}\n"
            f"- 请求数量：{cnt}\n"
            f"- 任务状态：已完成\n"
            + "\n".join(file_lines)
            + "\n"
        )

    if tname == "split_dataset":
        counts = data.get("counts") or {}
        ratios = data.get("ratios") or {}
        src = (data.get("source") or "").strip() or "—"
        return (
            "数据集划分已完成！\n\n"
            f"- 源文件：`{src}`\n"
            f"- 比例：train {ratios.get('train', '—')} / val {ratios.get('val', '—')} / "
            f"test {ratios.get('test', '—')}\n"
            f"- 数量：train {counts.get('train', 0)} / val {counts.get('val', 0)} / "
            f"test {counts.get('test', 0)}\n"
            + "\n".join(file_lines)
            + "\n"
        )

    if tname == "convert_image":
        mode = (data.get("mode") or args.get("mode") or "convert").strip()
        fmt = (data.get("output_format") or args.get("output_format") or "").strip() or "—"
        title = {
            "augment": "数据增强已完成！",
            "repair": "图片修复已完成！",
        }.get(mode, "图片处理已完成！")
        extras = [f"- 处理模式：{mode}", f"- 输出格式：{fmt}"]
        if data.get("converted") is not None:
            extras.append(f"- 转换数量：{data.get('converted')}")
        if data.get("augmented") is not None:
            extras.append(f"- 增强样本：{data.get('augmented')}")
        msg = (data.get("message") or "").strip()
        body = "\n".join(extras + file_lines)
        return f"{title}\n\n{body}\n" + (f"\n{msg}\n" if msg and "workspace/downloads" not in msg else "")

    if tname == "generate_image":
        extras = [
            f"- 模型：{(data.get('model') or '').strip() or '—'}",
            f"- 尺寸：{(data.get('size') or '').strip() or '—'}",
            f"- 张数：{data.get('count') or 1}",
        ]
        msg = (data.get("message") or "").strip()
        return (
            "图片已生成！\n\n"
            + "\n".join(extras + file_lines)
            + "\n"
            + (f"\n{msg}\n" if msg and "workspace/downloads" not in msg else "")
        )

    if tname == "scan_document":
        pages = data.get("pages") or 1
        extras = [
            f"- 扫描页数：{pages}",
            f"- 增强模式：{data.get('enhance_mode') or 'document'}",
            f"- OCR：{'成功' if data.get('ocr') else '未执行/失败'}",
            "- 版面保真：是",
        ]
        if data.get("certificate"):
            extras.append("- 类型：证书/证件（彩色保真）")
        formats = data.get("formats") or []
        if formats:
            extras.append(f"- 导出格式：{', '.join(formats)}")
        deskew = data.get("deskew") or []
        if isinstance(deskew, list) and deskew:
            modes = [str(m.get("deskew") or "none") for m in deskew if isinstance(m, dict)]
            if any(m != "none" for m in modes):
                extras.append(f"- 纠偏：{', '.join(modes)}")
        if data.get("ocr_warning"):
            extras.append(f"- 说明：{data.get('ocr_warning')}")
        multi = data.get("downloads") or []
        if isinstance(multi, list) and len(multi) > 1:
            file_lines = []
            for item in multi:
                if not isinstance(item, dict):
                    continue
                n = (item.get("filename") or "").strip()
                if not n:
                    continue
                file_lines.append(f"- 下载：`workspace/downloads/{n}`")
        title = "证书图已处理完成！" if data.get("certificate") else "文档扫描已完成！"
        msg = (data.get("message") or "").strip()
        return (
            title + "\n\n"
            + "\n".join(extras + file_lines)
            + "\n"
            + (f"\n{msg}\n" if msg and "workspace/downloads" not in msg else "")
        )

    if tname == "convert_audio":
        from urllib.parse import quote

        fmt = (data.get("output_format") or args.get("output_format") or "").strip() or "—"
        extras = [f"- 输出格式：{fmt}"]
        if data.get("converted") is not None:
            extras.append(f"- 转换数量：{data.get('converted')}")
        names: List[str] = []
        multi = data.get("downloads") or []
        if isinstance(multi, list):
            for item in multi:
                if not isinstance(item, dict):
                    continue
                n = (item.get("filename") or "").strip()
                if n and n not in names:
                    names.append(n)
        if fname and fname not in names:
            names.insert(0, fname)
        if names:
            file_lines = ["## 最终文档", "", "已生成可直接下载的最终文件：", ""]
            for n in names:
                file_lines.append(f"- [{n}](/api/download/{quote(n)})")
            return "音频处理已完成！\n\n" + "\n".join(extras) + "\n\n" + "\n".join(file_lines) + "\n"
        return "音频处理已完成！\n\n" + "\n".join(extras + file_lines) + "\n"

    if tname == "convert_model":
        fmt = (data.get("output_format") or args.get("output_format") or "onnx").strip()
        src = (data.get("source_name") or "").strip() or "—"
        return (
            "模型转换已完成！\n\n"
            f"- 源模型：`{src}`\n"
            f"- 目标格式：{fmt}\n"
            + "\n".join(file_lines)
            + "\n"
        )

    if tname == "make_batch_zip":
        cnt = data.get("count") or "—"
        return (
            "文件打包已完成！\n\n"
            f"- 文件数量：{cnt}\n"
            + "\n".join(file_lines)
            + "\n"
        )

    if tname == "fill_word_template":
        filled = data.get("filled_count")
        slots = data.get("slot_count")
        extras = []
        if filled is not None and slots is not None:
            extras.append(f"- 写入字段：{filled}/{slots}")
        eng = (data.get("engine") or "").strip()
        if eng:
            extras.append(f"- 引擎：{eng}")
        msg = (data.get("message") or "").strip()
        body = "\n".join(extras + file_lines)
        return "模板填表已完成！\n\n" + body + "\n" + (f"\n{msg}\n" if msg else "")

    if tname == "export_word_pdf":
        eng = (data.get("engine") or "").strip()
        note = (data.get("engine_note") or "").strip()
        extras = []
        if eng:
            extras.append(f"- 引擎：{eng}")
        if note:
            extras.append(f"- 说明：{note}")
        return "Word 转 PDF 已完成！\n\n" + "\n".join(extras + file_lines) + "\n"

    if tname == "merge_word_docs":
        eng = (data.get("engine") or "").strip()
        note = (data.get("engine_note") or "").strip()
        extras = []
        if eng:
            extras.append(f"- 引擎：{eng}")
        if note:
            extras.append(f"- 说明：{note}")
        return "Word 合并已完成！\n\n" + "\n".join(extras + file_lines) + "\n"

    if tname == "process_text":
        mode = (data.get("mode") or args.get("mode") or "clean").strip()
        fmt = (data.get("output_format") or "md").strip()
        text = (data.get("text") or "").strip()
        head = f"文稿处理已完成（{mode} → {fmt}）！\n\n"
        mid = f"{text}\n\n---\n\n" if text and fmt != "docx" else (
            f"{text}\n\n---\n\n" if text else ""
        )
        note = ""
        if fmt == "docx":
            note = "- 说明：按标准排版（标题黑体/正文宋体小四，表格三线表）\n"
        return head + mid + note + "\n".join(file_lines) + "\n"

    if tname == "get_today_news":
        digest = (data.get("digest") or "").strip()
        cnt = data.get("count") or "—"
        head = f"今日 AI 资讯简报已生成（{cnt} 篇）！\n\n"
        mid = f"{digest}\n\n---\n\n" if digest else ""
        return head + mid + "\n".join(file_lines) + "\n"

    msg = (data.get("message") or "").strip()
    title = "任务已完成！"
    body = "\n".join(file_lines)
    return f"{title}\n\n{body}\n" + (f"\n{msg}\n" if msg and "workspace/downloads" not in msg else "")


class YunZhanAgent:
    def __init__(
        self,
        tools: ToolRegistry,
        api_key: Optional[str] = None,
        *,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        extra_system: str = "",
    ):
        self.tools = tools
        key = (api_key or DASHSCOPE_API_KEY or "").strip()
        if not key:
            raise RuntimeError(
                "未配置 DSZ_KEY / KIMI_API_KEY / DASHSCOPE_API_KEY / OPENAI_API_KEY，请在 agent/.env 中填写"
            )
        self.client = OpenAI(
            api_key=key,
            base_url=(base_url or LLM_BASE_URL).rstrip("/"),
            timeout=LLM_TIMEOUT,
        )
        try:
            from vendor.openai_compat import instrument_openai_client

            instrument_openai_client(self.client, source="agent")
        except Exception:
            pass
        self.model = (model or LLM_MODEL).strip()
        self.temperature = LLM_TEMPERATURE if temperature is None else float(temperature)
        self.extra_system = (extra_system or "").strip()
        self.name = AGENT_NAME
        # 深度搜索仅「多智能体 Co-Sight」模式提供，单智能体恒为关闭。
        # 传入的 enable_deep_search 对单智能体一律忽略（前端不再下发，后端也不放行）。
        self._deep_search_enabled = False

    def _openai_tools_for_round(self, tool_mode: bool) -> Optional[List[Dict[str, Any]]]:
        if not tool_mode:
            return None
        # 单智能体不下发 deep_search，模型看不到也就不会误调用；
        # 即便模型凭记忆直接点名调用，下方也有二级拦截。
        exclude = {"deep_search"}
        tools = self.tools.openai_tools(exclude=exclude)
        return tools or None

    def _messages_with_system(
        self,
        history: List[Dict[str, Any]],
        *,
        enriched_last_user: Optional[str] = None,
        api_mcp: bool = False,
        tool_mode: bool = False,
    ) -> List[Dict[str, Any]]:
        sys = system_prompt(
            api_mcp=api_mcp,
            tool_mode=tool_mode,
            deep_search=self._deep_search_enabled,
        )
        if self.extra_system:
            sys = sys + "\n\n" + self.extra_system
        msgs: List[Dict[str, Any]] = [
            {
                "role": "system",
                "content": sys,
            }
        ]
        for i, m in enumerate(history):
            role = m.get("role")
            if role not in ("user", "assistant", "tool"):
                continue
            content = m.get("content") or ""
            if (
                enriched_last_user is not None
                and role == "user"
                and i == len(history) - 1
            ):
                content = enriched_last_user
            item: Dict[str, Any] = {"role": role, "content": content}
            if role == "assistant" and m.get("tool_calls"):
                item["tool_calls"] = m["tool_calls"]
            if role == "tool":
                item["tool_call_id"] = m.get("tool_call_id") or ""
                if m.get("name"):
                    item["name"] = m["name"]
            msgs.append(item)
        return msgs

    def _stream_one_round(
        self,
        history: List[Dict[str, Any]],
        *,
        enriched_last_user: Optional[str] = None,
        api_mcp: bool = False,
        tool_mode: bool = False,
    ) -> Generator[Dict[str, Any], None, Dict[str, Any]]:
        tools_payload = self._openai_tools_for_round(tool_mode)
        from vendor.openai_compat import chat_completion_extra_body

        create_kwargs: Dict[str, Any] = dict(
            model=self.model,
            messages=self._messages_with_system(
                history,
                enriched_last_user=enriched_last_user,
                api_mcp=api_mcp,
                tool_mode=tool_mode,
            ),
            tools=tools_payload,
            tool_choice="auto" if tool_mode and tools_payload else None,
            stream=True,
            temperature=self.temperature,
        )
        extra = chat_completion_extra_body()
        if extra:
            create_kwargs["extra_body"] = extra
        # stream_options.include_usage 由 instrument_openai_client 注入并落盘
        stream = call_with_retry(
            lambda: self.client.chat.completions.create(**create_kwargs),
            retries=3,
            base_delay=1.5,
        )
        content_parts: List[str] = []
        tc_map: Dict[int, Dict[str, str]] = {}

        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta is None:
                continue
            if delta.content:
                content_parts.append(delta.content)
                yield {"type": "delta", "text": delta.content}
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = int(tc.index if tc.index is not None else 0)
                    slot = tc_map.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function:
                        if tc.function.name:
                            slot["name"] = (slot["name"] or "") + tc.function.name
                        if tc.function.arguments:
                            slot["arguments"] = (slot["arguments"] or "") + tc.function.arguments

        tool_calls = []
        for idx in sorted(tc_map.keys()):
            slot = tc_map[idx]
            if not slot.get("name"):
                continue
            tool_calls.append(
                {
                    "id": slot.get("id") or f"call_{idx}",
                    "type": "function",
                    "function": {
                        "name": slot["name"],
                        "arguments": slot.get("arguments") or "{}",
                    },
                }
            )
        return {"content": "".join(content_parts), "tool_calls": tool_calls}

    def _consume_round(
        self,
        history: List[Dict[str, Any]],
        out: Dict[str, Any],
        *,
        enriched_last_user: Optional[str] = None,
        api_mcp: bool = False,
        tool_mode: bool = False,
    ) -> Generator[Dict[str, Any], None, None]:
        gen = self._stream_one_round(
            history,
            enriched_last_user=enriched_last_user,
            api_mcp=api_mcp,
            tool_mode=tool_mode,
        )
        try:
            while True:
                ev = next(gen)
                yield ev
        except StopIteration as stop:
            if stop.value and isinstance(stop.value, dict):
                out.update(stop.value)

    def chat(
        self,
        user_text: str,
        history: Optional[List[Dict[str, Any]]] = None,
        *,
        mode: Optional[str] = None,
        enable_deep_search: Optional[bool] = None,
    ) -> Dict[str, Any]:
        final: Dict[str, Any] = {}
        for ev in self.chat_stream(
            user_text,
            history,
            mode=mode,
            enable_deep_search=enable_deep_search,
        ):
            if ev.get("type") == "final":
                final = {
                    "ok": True,
                    "reply": ev.get("reply"),
                    "history": ev.get("history"),
                    "tool_trace": ev.get("tool_trace") or [],
                    "agent": ev.get("agent"),
                    "sources": ev.get("sources") or [],
                    "mode": ev.get("mode"),
                }
            if ev.get("type") == "error":
                raise RuntimeError(ev.get("error") or "对话失败")
        if not final:
            raise RuntimeError("对话未产生结果")
        return final

    def chat_stream(
        self,
        user_text: str,
        history: Optional[List[Dict[str, Any]]] = None,
        *,
        mode: Optional[str] = None,
        enable_deep_search: Optional[bool] = None,
    ) -> Generator[Dict[str, Any], None, None]:
        history = list(history or [])
        history.append({"role": "user", "content": user_text})
        tool_trace: List[Dict[str, Any]] = []
        # 注：mode / enable_deep_search 保留在签名里供调用方兼容，本函数不使用——
        # 统一对话模式下不再区分「聊天 / 工具」路由；深度搜索只属于多智能体。
        self._deep_search_enabled = False
        self._deep_search_enabled = False

        try:
            yield {"type": "session", "agent": self.name}
            if self._deep_search_enabled:
                yield {"type": "info", "text": "深度搜索已开启"}

            # AGENT_KB_CHAT=0 时可关闭知识库注入；默认开启（概念/算法优先检索课程库）
            make_like = kb_tutor.is_tool_or_make_intent(user_text, history)

            # 上传附件：服务端抽取真实内容注入上下文。
            # 此前模型只能看到「文件路径: xxx」却无工具能读内容，表现为「上传了也读不出来」。
            #
            # 注意：附件抽取（尤其图片走视觉模型）是**同步长任务**，可能几十秒。
            # 这期间若一个字节都不发，浏览器侧 SSE 会判定连接空闲并报 network error
            # → 用户看到「网络中断或请求超时」。所以放到线程里跑，期间持续发心跳。
            attach_block = ""
            attach_metas: List[Dict[str, Any]] = []
            try:
                from services.attachment_context import build_attachment_context

                _err_box: List[BaseException] = []
                _res: List[Any] = []

                # history 传入是为了「本轮没带附件时沿用上一轮的附件」：
                # 用户说「重新按模板编写」时不该被迫重传文件。
                # history 末条就是本轮 user 消息，故只回看更早的部分。
                _prev = history[:-1] if history else []

                def _extract() -> None:
                    try:
                        _res.extend(build_attachment_context(user_text, history=_prev))
                    except BaseException as e:  # noqa: BLE001
                        _err_box.append(e)

                _ctx = contextvars.copy_context()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(_ctx.run, _extract)
                    while not fut.done():
                        yield {
                            "type": "heartbeat",
                            "tool": "read_uploads",
                            "ts": int(time.time()),
                        }
                        time.sleep(8)
                    fut.result()
                if _err_box:
                    raise _err_box[0]
                if len(_res) >= 2:
                    attach_block, attach_metas = _res[0], (_res[1] or [])
            except Exception as e:  # noqa: BLE001
                attach_block, attach_metas = "", []
                logger.warning("attachment context failed: %s", e)
            if attach_block:
                yield {
                    "type": "attachment",
                    "count": len(attach_metas or []),
                    # inferred=True：本轮没上传，是沿用上一轮的附件，前端可据此提示用户
                    "inferred": bool((attach_metas or [{}])[0].get("inferred")),
                    # mode=full 注入了正文；listing 只列清单（像换话题了），仅作备用提示
                    "mode": (attach_metas or [{}])[0].get("mode") or "full",
                    "files": [
                        {
                            "name": (m or {}).get("name"),
                            "kind": (m or {}).get("kind"),
                            "ok": bool((m or {}).get("ok")),
                            "inferred": bool((m or {}).get("inferred")),
                            "mode": (m or {}).get("mode") or "full",
                        }
                        for m in (attach_metas or [])
                    ],
                }
                logger.info(
                    "attachment context injected: %d file(s), %d chars",
                    len(attach_metas or []),
                    len(attach_block),
                )

            if make_like:
                enriched = user_text.strip()
                kb = {
                    "ok": True,
                    "hits": 0,
                    "sources": [],
                    "kb_block": "",
                    "skipped": "tool_make_mode",
                }
            else:
                enriched, kb = kb_tutor.build_enriched_user_message(
                    user_text, history=history
                )
            if attach_block:
                enriched = (
                    (enriched or user_text).rstrip()
                    + "\n\n"
                    + attach_block
                )

            api_mcp = bool(kb.get("api_mcp")) and not make_like
            yield {
                "type": "kb",
                "hits": int(kb.get("hits") or 0),
                "sources": kb.get("sources") or [],
                "citations": kb.get("citations")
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
                    for s in (kb.get("sources") or [])
                    if isinstance(s, dict)
                ],
                "skipped": kb.get("skipped"),
                "warning": kb.get("warning") or kb.get("error"),
                "mode": "auto",
                "intent": "make" if make_like else "qa",
                "deep_search": self._deep_search_enabled,
            }

            # 不做前端式自动抢答：意图与工具选择交给大模型
            use_enriched = enriched
            first_round = True
            for _ in range(MAX_TOOL_ROUNDS):
                round_out: Dict[str, Any] = {"content": "", "tool_calls": []}
                for ev in self._consume_round(
                    history,
                    round_out,
                    enriched_last_user=use_enriched if first_round else None,
                    api_mcp=api_mcp,
                    tool_mode=True,
                ):
                    yield ev
                first_round = False

                tool_calls = round_out.get("tool_calls") or []
                content = round_out.get("content") or ""

                if not tool_calls:
                    # 仅当用户明确要求 ZIP 媒体转换且模型空口拒绝时兜底
                    from services.auto_zip_convert import (
                        has_explicit_zip_media_convert_intent,
                        looks_like_zip_refusal,
                        run_zip_media_convert,
                    )

                    if has_explicit_zip_media_convert_intent(user_text) and (
                        looks_like_zip_refusal(content)
                        or ("不支持" in content or "无法" in content)
                    ):
                        auto = run_zip_media_convert(
                            user_text, history, force=True
                        )
                        if auto:
                            tool_name = auto["tool"]
                            args = auto["arguments"]
                            result = auto["result"]
                            reply = auto["reply"]
                            yield {
                                "type": "tool_start",
                                "tool": tool_name,
                                "arguments": json.dumps(args, ensure_ascii=False),
                            }
                            tool_trace.append(
                                {
                                    "tool": tool_name,
                                    "arguments": args,
                                    "result": result,
                                }
                            )
                            yield {
                                "type": "tool_result",
                                "tool": tool_name,
                                "result": result,
                            }
                            yield {"type": "replace", "text": reply}
                            history.append({"role": "assistant", "content": reply})
                            yield {
                                "type": "final",
                                "reply": reply,
                                "history": history,
                                "tool_trace": tool_trace,
                                "agent": self.name,
                                "sources": [],
                                "mode": "auto",
                            }
                            return

                    # .pt → ONNX 等：禁止空讲教程，直接转或提醒上传
                    low = (user_text or "").lower()
                    # 附件文件名 + 注入正文；用户只说「转换成onn」也要认
                    attach_blob = " ".join(
                        str((m or {}).get("name") or "")
                        for m in (attach_metas or [])
                    ).lower()
                    blob_for_model = (
                        f"{low} {attach_blob} {(attach_block or '')[:1500].lower()} "
                        f"{(content or '')[:1500].lower()}"
                    )
                    has_model_file = any(
                        x in blob_for_model
                        for x in (".pt", ".pth", ".pkl", ".onnx", "yolo", "模型")
                    ) or any(
                        str((m or {}).get("name") or "").lower().endswith(
                            (".pt", ".pth", ".pkl", ".onnx")
                        )
                        for m in (attach_metas or [])
                    )
                    convert_ask = any(
                        k in (user_text or "")
                        for k in ("转成", "转换成", "转换", "导出", "export")
                    ) or bool(
                        re.search(r"(?:转成|转换成|to)\s*onn", user_text or "", re.I)
                    )
                    wants_onnx = any(
                        x in blob_for_model for x in ("onnx", "onn", "tflite")
                    ) or convert_ask
                    model_intent = has_model_file and convert_ask
                    tutorialish = any(
                        k in (content or "")
                        for k in (
                            "pip install",
                            "ultralytics",
                            "常见方法",
                            "通用知识",
                        )
                    )
                    if model_intent and (tutorialish or wants_onnx or "tflite" in low):
                        from tools import model_convert as _mc

                        args = {
                            "requirement": user_text,
                            "output_format": "onnx",
                        }
                        if "tflite" in low:
                            args["output_format"] = "tflite"
                        yield {
                            "type": "tool_start",
                            "tool": "convert_model",
                            "arguments": json.dumps(args, ensure_ascii=False),
                        }
                        try:
                            result_obj = _mc.convert_model(**args)
                            result = json.dumps(
                                result_obj, ensure_ascii=False, default=str
                            )
                            reply = _build_download_reply(
                                "convert_model", result_obj, args
                            )
                        except FileNotFoundError:
                            result = json.dumps(
                                {"ok": False, "error": "请先上传模型文件"},
                                ensure_ascii=False,
                            )
                            reply = "请先上传模型文件（如 .pt / .pth）。"
                        except Exception as e:
                            result = json.dumps(
                                {"ok": False, "error": str(e)}, ensure_ascii=False
                            )
                            reply = f"模型转换失败：{e}"
                        tool_trace.append(
                            {
                                "tool": "convert_model",
                                "arguments": args,
                                "result": result,
                            }
                        )
                        yield {
                            "type": "tool_result",
                            "tool": "convert_model",
                            "result": result,
                        }
                        yield {"type": "replace", "text": reply}
                        history.append({"role": "assistant", "content": reply})
                        yield {
                            "type": "final",
                            "reply": reply,
                            "history": history,
                            "tool_trace": tool_trace,
                            "agent": self.name,
                            "sources": [],
                            "mode": "auto",
                        }
                        return

                    # 划分数据集：禁止空讲 train/val 教程，直接划分或提醒上传
                    split_intent = any(
                        k in (user_text or "")
                        for k in (
                            "划分数据集",
                            "数据集划分",
                            "train/val",
                            "train/val/test",
                            "划分 train",
                            "按 train",
                        )
                    ) or (
                        "划分" in (user_text or "")
                        and any(k in low for k in ("dataset", "zip", "train", "val"))
                    )
                    split_tutorial = any(
                        k in (content or "")
                        for k in (
                            "三个集合",
                            "常见划分比例",
                            "通用知识",
                            "train:val:test",
                        )
                    )
                    if split_intent and (
                        split_tutorial
                        or ".zip" in low
                        or "文件路径" in (user_text or "")
                    ):
                        from tools import dataset_split as _ds

                        args = {"requirement": user_text, "train": 0.8, "val": 0.2, "test": 0.0}
                        yield {
                            "type": "tool_start",
                            "tool": "split_dataset",
                            "arguments": json.dumps(args, ensure_ascii=False),
                        }
                        try:
                            result_obj = _ds.split_dataset(**args)
                            result = json.dumps(
                                result_obj, ensure_ascii=False, default=str
                            )
                            reply = _build_download_reply(
                                "split_dataset", result_obj, args
                            )
                        except FileNotFoundError:
                            result = json.dumps(
                                {"ok": False, "error": "请先上传数据集 zip"},
                                ensure_ascii=False,
                            )
                            reply = "请先上传要划分的数据集 zip。"
                        except Exception as e:
                            result = json.dumps(
                                {"ok": False, "error": str(e)}, ensure_ascii=False
                            )
                            reply = f"数据集划分失败：{e}"
                        tool_trace.append(
                            {
                                "tool": "split_dataset",
                                "arguments": args,
                                "result": result,
                            }
                        )
                        yield {
                            "type": "tool_result",
                            "tool": "split_dataset",
                            "result": result,
                        }
                        yield {"type": "replace", "text": reply}
                        history.append({"role": "assistant", "content": reply})
                        yield {
                            "type": "final",
                            "reply": reply,
                            "history": history,
                            "tool_trace": tool_trace,
                            "agent": self.name,
                            "sources": [],
                            "mode": "auto",
                        }
                        return

                    final_reply = kb_tutor.normalize_answer(content)
                    history.append({"role": "assistant", "content": final_reply})
                    if final_reply != content.strip():
                        yield {"type": "replace", "text": final_reply}
                    yield {
                        "type": "final",
                        "reply": final_reply,
                        "history": history,
                        "tool_trace": tool_trace,
                        "agent": self.name,
                        "sources": [] if make_like else (kb.get("sources") or []),
                        "mode": "auto",
                    }
                    return

                history.append(
                    {
                        "role": "assistant",
                        "content": content,
                        "tool_calls": tool_calls,
                    }
                )
                for tc in tool_calls:
                    name = tc["function"]["name"]
                    args = tc["function"].get("arguments") or "{}"
                    yield {"type": "tool_start", "tool": name, "arguments": args}
                    if name == "deep_search":
                        result = json.dumps(
                            {
                                "ok": False,
                                "error": "深度搜索仅「多智能体」模式提供：请在输入框左侧切换到多智能体后再使用。",
                            },
                            ensure_ascii=False,
                        )
                        tool_trace.append(
                            {"tool": name, "arguments": _parse_tool_args(args), "result": result}
                        )
                        yield {"type": "tool_result", "tool": name, "result": result}
                        history.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.get("id") or "",
                                "name": name,
                                "content": result,
                            }
                        )
                        continue
                    # 长耗时工具（简历/项目分析等）期间发心跳，避免浏览器 SSE 报 network error
                    result = None
                    err_box: List[BaseException] = []
                    # 线程池会丢 ContextVar：必须把当前登录用户绑定拷进工具线程，
                    # 否则 UPLOAD_DIR 会落到公共 uploads，表现为「上传区为空」
                    _uid = current_request_user_id()
                    _ctx = contextvars.copy_context()

                    def _run_tool(
                        _name=name, _args=args, _out=err_box, _user=_uid
                    ):
                        bind_request_user(_user)
                        try:
                            return self.tools.call(_name, _args)
                        except BaseException as e:  # noqa: BLE001
                            _out.append(e)
                            return None
                        finally:
                            bind_request_user(None)

                    with ThreadPoolExecutor(max_workers=1) as pool:
                        fut = pool.submit(_ctx.run, _run_tool)
                        while not fut.done():
                            yield {
                                "type": "heartbeat",
                                "tool": name,
                                "ts": int(time.time()),
                            }
                            time.sleep(8)
                        result = fut.result()
                    if err_box:
                        raise err_box[0]
                    if result is None:
                        result = json.dumps(
                            {"ok": False, "error": "工具执行无返回"},
                            ensure_ascii=False,
                        )
                    tool_trace.append({"tool": name, "arguments": args, "result": result})
                    yield {"type": "tool_result", "tool": name, "result": result}
                    try:
                        from services import destructive_confirm as _dc

                        conf = _dc.extract_confirm_payload(result)
                        if conf:
                            conf["tool"] = name
                            yield conf
                    except Exception:
                        pass
                    history.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "name": name,
                            "content": result,
                        }
                    )

                # 带下载产物的工具：成功则直接规范回复（多工具时优先 fill_word_template 的 .docx）
                if len(tool_calls) == 1:
                    tr = tool_trace[-1]
                    tname = tr.get("tool") or ""
                    data = _tool_result_dict(tr.get("result"))
                    err = str(data.get("error") or "")
                    if tname == "convert_model" and data.get("ok") is False and (
                        "请先上传" in err or "找不到文件" in err or "FileNotFound" in err
                    ):
                        reply = "请先上传模型文件（如 .pt / .pth）。"
                        yield {"type": "replace", "text": reply}
                        history.append({"role": "assistant", "content": reply})
                        yield {
                            "type": "final",
                            "reply": reply,
                            "history": history,
                            "tool_trace": tool_trace,
                            "agent": self.name,
                            "sources": [],
                            "mode": "auto",
                        }
                        return

                picked = _pick_download_tool_result(tool_trace, len(tool_calls))
                if picked:
                    tr, data = picked
                    tname = tr.get("tool") or ""
                    args = _parse_tool_args(tr.get("arguments"))
                    reply = _build_download_reply(tname, data, args)
                    yield {"type": "replace", "text": reply}
                    history.append({"role": "assistant", "content": reply})
                    yield {
                        "type": "final",
                        "reply": reply,
                        "history": history,
                        "tool_trace": tool_trace,
                        "agent": self.name,
                        "sources": [],
                        "mode": "auto",
                    }
                    return

                # 项目/简历分析：对话只给短摘要 + 最终文档；全文在 Word
                for tr in tool_trace[-len(tool_calls) :]:
                    if tr.get("tool") != "analyze_project_or_resume":
                        continue
                    data = _tool_result_dict(tr.get("result"))
                    report = (data.get("report") or "").strip()
                    atype = (data.get("analysis_type") or "").strip()
                    if atype == "interview" or data.get("questions"):
                        if len(report) < 40:
                            break
                    elif atype in ("resume", "resume_review"):
                        if len(report) < 80 and not (
                            data.get("docx_filename") or data.get("filename")
                        ):
                            break
                    elif len(report) < 200 and not (
                        data.get("docx_filename") or data.get("filename")
                    ):
                        break
                    from services.analyze_chat_summary import build_analyze_chat_reply

                    reply = kb_tutor.normalize_answer(build_analyze_chat_reply(data))
                    yield {"type": "replace", "text": reply}
                    history.append({"role": "assistant", "content": reply})
                    yield {
                        "type": "final",
                        "reply": reply,
                        "history": history,
                        "tool_trace": tool_trace,
                        "agent": self.name,
                        "sources": [],
                        "mode": "auto",
                    }
                    return

            final_reply = "工具调用轮次已达上限，请简化需求后重试。"
            history.append({"role": "assistant", "content": final_reply})
            yield {"type": "delta", "text": final_reply}
            yield {
                "type": "final",
                "reply": final_reply,
                "history": history,
                "tool_trace": tool_trace,
                "agent": self.name,
                "sources": [],
                "mode": "auto",
                "warning": "max_tool_rounds",
            }
        except Exception as e:
            yield {"type": "error", "error": friendly_llm_error(e)}
