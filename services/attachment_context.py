# -*- coding: utf-8 -*-
"""上传附件 → 对话上下文。

背景：用户在首页对话上传文件后，前端只把「文件路径: /abs/path」拼进用户消息。
此前的工具链里没有任何工具能读取 uploads/ 下文件的**内容**
（read_workspace_file 只对创作空间相对路径生效，list_workspace_files 只给文件名+大小），
于是模型只能靠文件名和字节数瞎猜，表现为「上传了文档/图片/zip，智能却读不出来」。

本模块在服务端**确定性**地把附件正文抽出来，随用户消息一起注入上下文：
    .txt .md .csv .json .py 等纯文本 → 直接读
    .docx / .xlsx / .pptx          → 解压 OOXML 去标签
    .pdf                            → pypdf 抽文本
    .zip                            → 列清单 + 抽取内部可读文本
    图片                            → 可选走视觉模型生成描述（否则提示走 OCR 工具）

安全
    - 路径必须落在 workspace 内，拒绝越权读取（/etc/passwd 等）
    - 单文件 / 总量双重截断，避免撑爆上下文
    - 图片视觉识别有开关与张数上限，失败静默降级，绝不阻塞对话
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

from config import WORKSPACE  # noqa: E402

# —— 可调阈值 ——
MAX_FILES = int(os.getenv("AGENT_ATTACH_CTX_MAX_FILES", "8"))
MAX_CHARS_PER_FILE = int(os.getenv("AGENT_ATTACH_CTX_CHARS", "60000"))
MAX_CHARS_TOTAL = int(os.getenv("AGENT_ATTACH_CTX_TOTAL", "150000"))
VISION_ENABLED = os.getenv("AGENT_ATTACH_VISION", "1").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)
VISION_MAX_IMAGES = int(os.getenv("AGENT_ATTACH_VISION_MAX", "2"))
VISION_TIMEOUT = float(os.getenv("AGENT_ATTACH_VISION_TIMEOUT", "25"))

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
# 明确不支持抽取正文的类型（二进制/压缩包以外）
UNKNOWN_BIN_HINT = {
    ".mp3", ".wav", ".mp4", ".avi", ".mov", ".mkv", ".flac", ".aac", ".ogg",
    ".pt", ".pth", ".onnx", ".bin", ".exe", ".dll", ".so",
}

# 图片附件的 OCR 提示词：按原图顺序完整还原文字，禁止摘要/润色
_IMAGE_OCR_PROMPT = """你是高精度 OCR 引擎。请按阅读顺序完整识别这张图上的全部文字并保持原有结构。

硬性要求：
1. 逐行原文输出，标题/列表/表格按原样用 Markdown 还原；切勿摘要、合并或重排。
2. 数字、金额、编号、日期必须逐字符准确再现（这是最容易被丢、也最关键的信息）。
3. 看不清的地方用 □，严禁猜测造字。
4. 只输出识别到的正文，不要加任何说明、翻译或评价。"""

# 回退提示词（通用视觉模型）：同样是「读全」，不是「摘要」
_IMAGE_FALLBACK_PROMPT = """请读取这张图上的全部文字并原样列出，同时用一句话说明画面用途。

硬性要求：
1. 图上每一行文字都要列出来，**不要摘要、不要省略、不要概括**。
2. 数字、金额、编号、日期必须逐字符准确再现。
3. 看不清的地方用 □，不要猜测。
4. 先输出文字内容，最后一行用「用途：」说明这是什么图。"""

# 「文件路径:」这类关键词。路径本身可能含空格（如「实验七 模板.docx」），
# 因此**不能**用 \S+ 去抓路径，只能靠关键词/换行来切边界。
_PATH_MARKER_RE = re.compile(r"(?:文件路径|文件|附件)\s*[:：]")

# ── 是否该沿用上一轮附件（「话题延续性」判断） ────────────────────────
# 背景：盲目继承会让纯知识问答也被塞进上一轮文档全文（实测一次多注几十 KB），
# 白白烧 token 且有答非所问风险。这里做便宜的确定性判断，不额外调 LLM。
#
# 优先级：文件指代 > 续作动作 > 短指令
_FILE_DEIXIS = (
    "这份", "这篇", "这个", "那个", "这些", "那些", "它", "它们", "它们俩",
    "上面", "刚才", "前面", "两者", "二者", "其中", "同上", "刚刚那份",
)
_FOLLOWUP_ACTION = (
    "再", "重新", "重做", "继续", "接着", "改成", "换成", "加上", "删掉",
    "导出", "转成", "转换为", "合并", "压缩", "排版", "按模板", "填一下",
    "补上", "照着", "按照", "帮我生成", "也生成",
)
# 自足型新知识提问：不需要任何文件即可回答
_NEW_TOPIC_RE = re.compile(
    r"(是什么|什么是|有何区别|的区别|介绍一下|讲解|讲讲|谈谈|聊聊|原理|"
    r"优缺点|如何写|怎么写|怎么用|如何做|什么是|举例说明)"
)
_QUESTION_END = ("?", "？", "吗", "呢")


def _clean_path(raw: str) -> str:
    return (raw or "").strip().strip("`\"'").strip()


def parse_attachment_paths(text: str) -> List[str]:
    """从用户消息里抽取「文件路径: xxx」形式的附件路径（去重、保序）。

    切分策略：以每个「文件路径:」关键词为起点，到**下一个关键词或行尾**为终点。
    这样同时兼容三种真实形态：
      - 前端标准输出：``text + "\\n" + "文件路径: a.docx\\n文件路径: b.docx"``
      - 首行与正文同行：``帮我处理 文件路径: a.docx``
      - 同一行挤多个：``文件路径: a.docx 文件路径: b.docx``
    并保留含空格的路径（不用 ``\\S+`` 截断）。
    """
    if not text:
        return []
    hits = list(_PATH_MARKER_RE.finditer(text))
    if not hits:
        return []
    out: List[str] = []
    seen = set()
    for i, h in enumerate(hits):
        # 终点：下一个关键词前，或行尾
        nl = text.find("\n", h.end())
        limit = nl if nl != -1 else len(text)
        if i + 1 < len(hits):
            limit = min(limit, hits[i + 1].start())
        v = _clean_path(text[h.end() : limit])
        if not v or v in seen:
            continue
        seen.add(v)
        out.append(v)
    return out


def recent_attachment_paths(
    history: Optional[List[Dict[str, Any]]],
    *,
    max_age_turns: int = 2,
) -> List[str]:
    """
    从对话历史里回溯「最近一轮带过附件」的消息，取出其附件路径。

    为什么需要：前端的做法是把附件拼成「文件路径: xxx」文本行塞进**当轮**消息。
    于是用户下一轮说「重新按照模板编写」时，那条消息里既没有路径、也没有内容，
    模型只能回「请把内容稿和模板都上传给我」——即使它俩上一轮刚被处理过。

    边界（有意保守）：只在最近 ``max_age_turns`` 条消息里找，且一旦遇到
    「带附件的用户消息」就停止回溯。不做全会话聚合，避免误用到很久以前的文件。

    返回：去重、保序的路径列表；找不到返回 []。
    """
    if not history:
        return []
    found: List[str] = []
    walked = 0
    for m in reversed(history):
        role = (m or {}).get("role")
        if role != "user":
            continue
        walked += 1
        paths = parse_attachment_paths(str((m or {}).get("content") or ""))
        if paths:
            found = paths
            break
        if walked >= max_age_turns:
            break
    if not found:
        return []
    out: List[str] = []
    seen = set()
    for p in found:
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
    return out


def _under_workspace(path: Path) -> bool:
    try:
        path.resolve().relative_to(WORKSPACE.resolve())
        return True
    except Exception:
        return False


def _kind_of(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext == ".zip":
        return "zip"
    if ext == ".pdf":
        return "pdf"
    if ext in {".docx", ".xlsx", ".pptx"}:
        return "office"
    if ext in UNKNOWN_BIN_HINT:
        return "binary"
    return "text"


def _zip_listing_text(path: Path) -> Tuple[str, int]:
    """列出 zip 内条目（名字 + 大小），不解压内容。"""
    import zipfile

    lines: List[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            total = len(infos)
            for info in infos[:80]:
                lines.append(f"  - {info.filename}  ({info.file_size} B)")
            if total > 80:
                lines.append(f"  … 共 {total} 个条目，仅列出前 80 个")
            return "\n".join(lines), total
    except Exception as e:
        logger.warning("zip listing failed (%s): %s", path.name, e)
        return "", 0


def _describe_image(path: Path) -> str:
    """读取图片内容：**通用视觉（读全提示词）优先，失败再退回 OCR 专属模型**。

    为什么这个顺序（3 轮实测，勿随意调换）：
      - 用户上传的多是**清晰截图/票据照片**，多模态大模型（kimi-k2.6）+「读全」提示词
        3/3 轮 4/4 全对；
      - qwen3.5-ocr 对扫描件快而准（scan_document 走它），但对清晰截图有**系统性字形误读**：
        3/3 轮把「云栈智助」读成「云栈智能」，且有概率整段漏行；
      - 因此截图场景 chat 更准，扫描件场景才轮到 OCR 补位。

    失败时返回空串（静默降级），绝不阻塞对话。
    """
    if not VISION_ENABLED:
        return ""
    try:
        import base64
        import mimetypes

        from services.vision_client import vision_chat

        data = path.read_bytes()
        if len(data) > 8 * 1024 * 1024:
            return ""
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        b64 = base64.b64encode(data).decode("ascii")
        image_part = {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}

        # 1) 通用视觉 + 「读全」提示词：截图/票据的主力路径。
        #    注意：**绝不能写「控制在 200 字内」**——实测会整行丢字（金额 ¥12,480.00 直接读没）。
        try:
            text = vision_chat(
                [
                    {
                        "role": "user",
                        "content": [image_part, {"type": "text", "text": _IMAGE_FALLBACK_PROMPT}],
                    }
                ],
                max_tokens=2000,
                temperature=float(os.getenv("AGENT_ATTACH_VISION_TEMP", "1")),
                timeout=VISION_TIMEOUT,
                kind="chat",
            ).strip()
        except Exception as e:  # noqa: BLE001
            logger.warning("attachment image chat-read failed (%s): %s", path.name, e)
            text = ""
        if text:
            if text.startswith("```"):
                import re as _re

                text = _re.sub(r"^```(?:markdown|md)?\s*", "", text)
                text = _re.sub(r"\s*```$", "", text).strip()
            if text:
                return text

        # 2) 回退：OCR 专属模型（扫描件/照片上更稳，qwen3.5-ocr ~1s）
        try:
            ocr_text = vision_chat(
                [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": _IMAGE_OCR_PROMPT},
                            image_part,
                        ],
                    }
                ],
                max_tokens=int(os.getenv("AGENT_ATTACH_OCR_TOKENS", "4000")),
                temperature=float(os.getenv("AGENT_ATTACH_OCR_TEMP", "0")) or None,
                timeout=VISION_TIMEOUT,
                kind="ocr",
            ).strip()
        except Exception as e:  # noqa: BLE001
            logger.warning("attachment image OCR failed (%s): %s", path.name, e)
            ocr_text = ""
        if ocr_text:
            if ocr_text.startswith("```"):
                import re as _re

                ocr_text = _re.sub(r"^```(?:markdown|md)?\s*", "", ocr_text)
                ocr_text = _re.sub(r"\s*```$", "", ocr_text).strip()
            return ocr_text
        return ""
    except Exception as e:  # noqa: BLE001
        logger.warning("vision describe failed (%s): %s", path.name, e)
        return ""


_IMG_CACHE: Dict[str, Tuple[float, str]] = {}


def _describe_image_cached(path: Path) -> str:
    try:
        st = path.stat()
        sig = (st.st_mtime, st.st_size)
    except Exception:
        sig = (0.0, 0)
    key = str(path)
    hit = _IMG_CACHE.get(key)
    if hit and hit[0] == sig[0] and len(_IMG_CACHE) < 200:
        return hit[1]
    desc = _describe_image(path)
    _IMG_CACHE[key] = (sig[0], desc)
    return desc


def _truncate(text: str, limit: int) -> Tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def read_attachment(path: str) -> Dict[str, Any]:
    """读取单个附件的内容摘要。

    返回 {ok, name, path, size, kind, text, truncated, note}
    """
    p = Path(path)
    out: Dict[str, Any] = {
        "ok": False,
        "name": p.name,
        "path": str(p),
        "size": 0,
        "kind": "",
        "text": "",
        "truncated": False,
        "note": "",
    }
    try:
        if not p.is_file():
            out["note"] = "文件不存在或已失效"
            return out
        out["size"] = p.stat().st_size
    except Exception as e:
        out["note"] = f"无法访问文件: {e}"
        return out

    if not _under_workspace(p):
        out["note"] = "文件不在 workspace 内，已拒绝读取"
        return out

    kind = _kind_of(p)
    out["kind"] = kind
    try:
        if kind == "image":
            desc = _describe_image_cached(p)
            if desc:
                out["text"] = desc
                out["ok"] = True
            else:
                out["ok"] = True
                out["note"] = (
                    "图片无法自动识别文字；如需提取图中文字或扫描成文档，"
                    "调用 scan_document(file_path=该路径) 做 OCR"
                )
            return out

        if kind == "zip":
            listing, total = _zip_listing_text(p)
            head = f"压缩包内共 {total} 个条目：\n{listing}" if total else ""
            try:
                from services.attachment_moderation import extract_text

                inner = extract_text(p, p.name)
            except Exception:
                inner = ""
            body = (head + ("\n\n内部文本文件节选：\n" + inner if inner else "")).strip()
            body, cut = _truncate(body, MAX_CHARS_PER_FILE)
            out["text"] = body
            out["truncated"] = cut
            out["ok"] = True
            if not inner and total:
                out["note"] = "压缩包内无可直接抽取的文本（多为图片/二进制）"
            return out

        # 文本 / office / pdf / 其它：统一走抽取器
        try:
            from services.attachment_moderation import extract_text

            text = extract_text(p, p.name)
        except Exception as e:
            text = ""
            out["note"] = f"内容抽取失败: {e}"
        if not text or not text.strip():
            if kind == "binary":
                out["note"] = "二进制/媒体文件，无文本内容；如需转码请调用对应转换工具"
            else:
                out["note"] = "未能抽取到文本内容（可能加密、扫描件或编码不支持）"
            out["ok"] = True
            return out
        text, cut = _truncate(text.strip(), MAX_CHARS_PER_FILE)
        out["text"] = text
        out["truncated"] = cut
        out["ok"] = True
        return out
    except Exception as e:  # noqa: BLE001
        out["note"] = f"读取失败: {e}"
        return out


def looks_like_followup(text: str) -> bool:
    """判断本轮消息是否像「对上一轮附件/产物的后续操作」。

    返回 False 时不应注入附件**正文**，最多只给一个轻量清单提醒。
    """
    t = (text or "").strip()
    if not t:
        return False
    # 明确指向已有文件或上下文内容 → 无条件视作续作（即便带问号）
    if any(h in t for h in _FILE_DEIXIS):
        return True
    asking = bool(_NEW_TOPIC_RE.search(t)) or t.endswith(_QUESTION_END)
    # 续作动作词，但必须是「在干活」而不是「在提问」
    if any(h in t for h in _FOLLOWUP_ACTION):
        return not asking
    # 无任何延续信号（「帮我写一首关于秋天的诗」这类）→ 视作换话题。
    # 注意不要加「短句子就视作续作」这种兜底：短的新指令照样是换话题。
    return False


def _listing_meta_info(path: str) -> Dict[str, Any]:
    """只取元信息（名字/大小/类型），不读正文——用于轻量提醒模式。"""
    p = Path(path)
    try:
        size = p.stat().st_size if p.is_file() else 0
    except Exception:  # noqa: BLE001
        size = 0
    return {
        "ok": False,
        "name": p.name,
        "path": str(p),
        "size": size,
        "kind": (_kind_of(p) if size else ""),
        "text": "",
        "truncated": False,
        "note": "" if size else "文件不存在或已失效",
    }


def build_attachment_context(
    text: str,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """扫描用户消息中的附件路径，生成可注入的上下文块。

    当本轮消息没带附件、但最近一轮带过时，沿用最近一轮的附件（inferred=True），
    这样「重新按照模板编写」这类后续指令不必让用户重新上传。

    返回 (context_block, metas)；无附件时返回 ("", [])。
    """
    paths = parse_attachment_paths(text)
    inherited = False
    if not paths and history:
        paths = recent_attachment_paths(history)
        inherited = bool(paths)
    if not paths:
        return "", []
    paths = paths[:MAX_FILES]

    # 沿用上一轮附件时：按「话题延续性」决定注入力度
    #   full    —— 明确是后续操作，注入正文（原行为）
    #   listing —— 像是换话题了，只提醒有哪些文件，不塞正文
    mode = "full"
    if inherited and not looks_like_followup(text):
        mode = "listing"
    full_body = mode == "full"

    metas: List[Dict[str, Any]] = []
    parts: List[str] = []
    used = 0
    img_count = 0
    for raw in paths:
        info = read_attachment(raw) if full_body else _listing_meta_info(raw)
        metas.append(
            {
                "name": info.get("name"),
                "path": info.get("path"),
                "size": info.get("size"),
                "kind": info.get("kind"),
                "ok": bool(info.get("ok")) and bool(info.get("text")),
                "note": info.get("note") or "",
                "inferred": inherited,
                "mode": mode,
            }
        )
        if info.get("kind") == "image":
            img_count += 1
            if img_count > VISION_MAX_IMAGES:
                info["text"] = ""
                info["note"] = "图片过多，已跳过自动识别；需要时用 scan_document 处理"
        body = (info.get("text") or "").strip()
        tail = ""
        if info.get("truncated"):
            tail += "\n（内容过长，已截断显示）"
        if info.get("note"):
            tail += f"\n（{info['note']}）"
        if not body:
            parts.append(
                f"【附件 {len(parts)+1}】{info.get('name')} "
                f"（{info.get('size')} 字节，类型：{info.get('kind') or '未知'}）"
                + tail
            )
            continue
        room = MAX_CHARS_TOTAL - used
        if room <= 0:
            parts.append(f"【附件 {len(parts)+1}】{info.get('name')}（内容过长，已省略）")
            continue
        if len(body) > room:
            body = body[:room] + "…（已达上下文总量上限）"
        used += len(body)
        parts.append(
            f"【附件 {len(parts)+1}】{info.get('name')} "
            f"（{info.get('size')} 字节，类型：{info.get('kind')}）\n"
            f"---- 文件内容开始 ----\n{body}\n---- 文件内容结束 ----" + tail
        )

    if not parts:
        return "", metas
    if mode == "listing":
        head = (
            "【上下文提示】上一轮用户上传过以下附件，本次未提供新文件。"
            "仅当本轮指令确实是在操作这些文件时才使用它们（此时请直接用给出的路径调用对应工具读取）；"
            "**不要用它们来回答无关问题，也不要要求用户重新上传**：\n\n"
        )
    elif inherited:
        head = (
            "【本次消息未带新附件】以下是**上一轮**用户上传的附件，服务端已抽取其真实内容。"
            "用户当前这句话是对这些文件的后续操作（例如「重新按模板编写」「再改一下」），"
            "请**直接基于这些文件继续处理，不要要求用户重新上传**：\n\n"
        )
    else:
        head = (
            "以下是用户随消息上传的附件，服务端已抽取其真实内容，"
            "请**依据这些实际内容**回答，不要凭文件名猜测，也不要说读不到文件：\n\n"
        )
    block = head + "\n\n".join(parts)
    return block, metas
