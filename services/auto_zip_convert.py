# -*- coding: utf-8 -*-
"""制作模式：ZIP 媒体转换自动执行，避免模型空口拒绝。"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import DOWNLOAD_DIR, UPLOAD_DIR, WORKSPACE
from tools.file_utils import resolve_local_path

_REFUSAL_MARKERS = (
    "不是图片文件",
    "只支持单个图片",
    "无法直接将 zip",
    "无法直接将 ZIP",
    "需要先把 ZIP",
    "需要先把 zip",
    "解压后再处理",
    "压缩包，而图片转换",
)


def looks_like_zip_refusal(text: str) -> bool:
    t = text or ""
    if not any(m in t for m in _REFUSAL_MARKERS):
        return False
    # 须同时像「媒体转换」语境，避免泛泛追问触发 force
    return any(k in t.lower() for k in ("zip", "压缩", "图片", "音频", "convert", "jpg", "mp3"))


def is_project_analysis_intent(text: str) -> bool:
    """用户要做项目/代码/简历分析，而非 ZIP 媒体转换。"""
    t = text or ""
    low = t.lower()
    keys = (
        "分析项目",
        "项目分析",
        "分析这个项目",
        "分析下这个项目",
        "重新分析",
        "再分析",
        "重做分析",
        "重跑分析",
        "再次分析",
        "代码分析",
        "分析代码",
        "评审项目",
        "项目评审",
        "代码评审",
        "评估项目",
        "评估这个工程",
        "解读项目",
        "看看这个项目",
        "analyze",
        "code review",
        "review this project",
        "简历分析",
        "简历优化",
        "面试题",
    )
    if any(k in t or k in low for k in keys):
        return True
    # 「分析一下」必须带项目/代码语境，避免挡住「分析一下图片清晰度」
    if "分析" in t and any(
        k in t or k in low
        for k in ("项目", "代码", "工程", "仓库", "源码", "简历", "答辩", ".zip", "压缩包")
    ):
        return True
    return False


def is_dataset_intent(text: str) -> bool:
    t = text or ""
    return any(
        k in t
        for k in (
            "数据集",
            "爬取图片",
            "爬图",
            "抓取并清洗",
            "做数据",
            "make_image_dataset",
            "划分数据集",
            "数据集划分",
            "split_dataset",
        )
    )


def is_pack_only_intent(text: str) -> bool:
    """打包成新 zip / 批量打包，不是媒体转码。"""
    t = text or ""
    if any(k in t for k in ("打包", "打成新", "合成压缩包", "批量打包", "make_batch_zip")):
        if not re.search(r"转成\s*(jpg|jpeg|png|webp|mp3|wav|flac|aac)", t, flags=re.I):
            return True
    if re.search(r"转成\s*(一个)?新的?\s*压缩包", t):
        return True
    return False


def is_news_intent(text: str) -> bool:
    t = (text or "").lower()
    return any(
        k in t
        for k in (
            "今日资讯",
            "资讯摘要",
            "ai资讯",
            "ai新闻",
            "钛媒体",
            "tmtpost",
            "快报",
            "爬取新闻",
            "今天的ai新闻",
            "新闻简报",
            "获取今天的ai",
            "获取今天ai",
        )
    )


def is_word_merge_intent(text: str) -> bool:
    t = text or ""
    return any(k in t for k in ("合并word", "合并文档", "合并几个docx", "merge_word", "把文档合并"))


def is_text_process_intent(text: str) -> bool:
    t = text or ""
    return any(
        k in t
        for k in ("文稿清理", "文稿摘要", "改写文稿", "提炼大纲", "清理口语", "process_text")
    )


def is_template_fill_intent(text: str) -> bool:
    t = text or ""
    if any(
        k in t
        for k in (
            "按模板",
            "按照模板",
            "模板编写",
            "模板填写",
            "模板填充",
            "填充模板",
            "填模板",
            "模板版式",
            "按模板处理",
            "模板文档",
            "fill_word_template",
        )
    ):
        return True
    return "模板" in t and any(k in t for k in ("编写", "填写", "填充", "填表", "版式"))


def is_blocking_non_media_intent(text: str) -> bool:
    """这些意图下绝不能走 ZIP 媒体转换。"""
    return (
        is_project_analysis_intent(text)
        or is_dataset_intent(text)
        or is_pack_only_intent(text)
        or is_news_intent(text)
        or is_word_merge_intent(text)
        or is_text_process_intent(text)
        or is_template_fill_intent(text)
    )


def _extract_zip_refs(text: str) -> List[str]:
    raw = text or ""
    found: List[str] = []
    patterns = [
        r'["\']([^"\']+?\.zip)["\']',
        r"([A-Za-z]:[\\/][^\s\"'<>]+\.zip)",
        r"((?:workspace|uploads|downloads)[\\/][^\s\"'<>]+\.zip)",
        r"([\w.\u4e00-\u9fff\-]+?\.zip)",
    ]
    for pat in patterns:
        for m in re.finditer(pat, raw, flags=re.I):
            item = (m.group(1) or "").strip().strip("`")
            if item and item.lower().endswith(".zip") and item not in found:
                found.append(item)
    return found


def _latest_zip() -> Optional[Path]:
    """优先 uploads 里最新的 zip（用户上传源）。仅在用户已指明转换且未写路径时慎用。"""
    for base in (UPLOAD_DIR, DOWNLOAD_DIR):
        if not base.is_dir():
            continue
        cands = [p for p in base.glob("*.zip") if p.is_file()]
        if not cands:
            continue
        cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return cands[0]
    return None


def _has_explicit_media_target(text: str) -> bool:
    """必须出现明确媒体目标格式、增强意图，或「图片/音频 + 转换动词」。"""
    t = text or ""
    low = t.lower()
    if any(k in t for k in ("数据增强", "图像增强", "图片增强", "样本增强")) or "augment" in low:
        return True
    if re.search(
        r"(转成|转换为?|转码|convert(?:\s+to)?)\s*"
        r"(jpg|jpeg|png|webp|bmp|gif|mp3|wav|flac|aac|ogg|m4a)\b",
        low,
    ):
        return True
    if re.search(r"(jpg|jpeg|png|webp|mp3|wav)\s*(格式)?\s*$", low.strip()):
        return True
    if ("图片" in t or "图像" in t) and re.search(r"(转成|转换为?|转码|转换格式|convert)", t):
        return True
    if ("音频" in t or "声音" in t) and re.search(r"(转成|转换为?|转码|转换格式|convert)", t):
        return True
    return False


def has_explicit_zip_media_convert_intent(text: str) -> bool:
    """当前用户话术是否明确要求 ZIP 图片/音频转换（供 force 门槛使用）。"""
    t = (text or "").strip()
    if not t:
        return False
    if is_blocking_non_media_intent(t):
        return False
    has_zip = (
        ".zip" in t.lower()
        or "压缩包" in t
        or "压缩文件" in t
        or re.search(r"(?<![a-z])zip(?![a-z])", t.lower()) is not None
        or bool(_extract_zip_refs(t))
    )
    if not has_zip:
        return False
    return _has_explicit_media_target(t)


def detect_zip_media_convert(
    user_text: str,
    history: Optional[List[Dict[str, Any]]] = None,
    *,
    force: bool = False,
) -> Optional[Tuple[str, str, Path]]:
    """
    若用户意图为 ZIP 图片/音频转换，返回 (tool_name, requirement, zip_path)。
    分析项目 / 模板 / 数据集 / 仅打包 绝不抢答；force 也不得绕过这些排除。
    """
    _ = history  # 故意不用历史里的 zip，避免串任务
    text = (user_text or "").strip()
    if not text and not force:
        return None
    low = text.lower()

    # 高优先级排除：force 也不可突破
    if is_blocking_non_media_intent(text):
        return None
    if "不要转换" in text or "只列出" in text:
        return None

    has_zip_in_msg = (
        ".zip" in low
        or "压缩包" in text
        or "压缩文件" in text
        or re.search(r"(?<![a-z])zip(?![a-z])", low) is not None
        or bool(_extract_zip_refs(text))
    )
    if not has_zip_in_msg and not force:
        return None

    want_convert = force or _has_explicit_media_target(text)
    if not want_convert:
        return None
    # force 时仍要求用户话术像媒体转换（防止仅因模型说了「请问您是要」就转码）
    if force and not has_explicit_zip_media_convert_intent(text):
        # 允许：当前句已含 zip + 明确格式；否则拒绝用磁盘最新 zip 兜底
        if not (_has_explicit_media_target(text) and has_zip_in_msg):
            return None

    audio_hit = None
    for cand in ("mp3", "wav", "flac", "aac", "ogg", "m4a", "wma"):
        if re.search(rf"(?:转成|转换为?|转码|to)\s*{cand}\b", low):
            audio_hit = cand
            break
    if ("音频" in text or "声音" in text) and re.search(r"(转成|转换为?|转码|转换格式)", text):
        audio_hit = audio_hit or "mp3"

    image_hit = None
    for cand in ("jpg", "jpeg", "png", "webp", "bmp", "gif", "tiff", "tif"):
        if re.search(rf"(?:转成|转换为?|转码|to)\s*{cand}\b", low):
            image_hit = "jpg" if cand == "jpeg" else cand
            break
    if ("图片" in text or "图像" in text) and re.search(r"(转成|转换为?|转码|转换格式)", text):
        image_hit = image_hit or "jpg"
    # 数据增强默认 jpg 输出
    if any(k in text for k in ("数据增强", "图像增强", "图片增强", "样本增强")) or "augment" in low:
        image_hit = image_hit or "jpg"

    if not audio_hit and not image_hit:
        return None

    zip_path = None
    for ref in _extract_zip_refs(text):
        name = Path(ref.replace("\\", "/")).name
        for base in (UPLOAD_DIR, DOWNLOAD_DIR, WORKSPACE):
            cand = (base / name).resolve()
            if cand.is_file():
                zip_path = cand
                break
        if zip_path:
            break
        try:
            p = resolve_local_path(ref)
            if p.is_file() and p.suffix.lower() == ".zip":
                zip_path = p
                break
        except Exception:
            continue
    if zip_path is None and has_zip_in_msg and (audio_hit or image_hit):
        if re.search(r"(uploads?|下载|workspace|压缩包|zip)", low):
            zip_path = _latest_zip()
    if zip_path is None:
        return None

    if audio_hit and (image_hit is None or "音频" in text or "声音" in text):
        return ("convert_audio", f"转成{audio_hit}", zip_path)

    fmt = image_hit or "jpg"
    if any(k in text for k in ("数据增强", "图像增强", "图片增强", "样本增强")) or "augment" in low:
        return ("convert_image", "数据增强，每张生成 5 份", zip_path)
    return ("convert_image", f"转成{fmt}", zip_path)


def run_zip_media_convert(
    user_text: str,
    history: Optional[List[Dict[str, Any]]] = None,
    *,
    force: bool = False,
) -> Optional[Dict[str, Any]]:
    """执行自动 ZIP 转换；成功/失败均返回含 reply 的结果。"""
    detected = detect_zip_media_convert(user_text, history, force=force)
    if not detected:
        return None
    tool_name, requirement, zip_path = detected
    args = {"file_path": str(zip_path), "requirement": requirement}

    try:
        if tool_name == "convert_image":
            from tools.image_convert import convert_image

            result = convert_image(file_path=str(zip_path), requirement=requirement)
        else:
            from tools.audio_convert import convert_audio

            result = convert_audio(file_path=str(zip_path), requirement=requirement)
    except Exception as e:
        reply = (
            f"已识别 ZIP 转换任务，但处理失败：{e}\n\n"
            f"- 尝试文件：`{zip_path}`\n"
            f"- 需求：{requirement}\n"
        )
        return {
            "tool": tool_name,
            "arguments": args,
            "result": {"ok": False, "error": str(e)},
            "reply": reply,
        }

    fname = result.get("filename") or Path(result.get("download_path") or "").name
    converted = result.get("converted", 0)
    kept = result.get("kept", 0)
    msg = (result.get("message") or "已处理完成").split("；输出")[0].split("，输出")[0].rstrip("；， ")
    reply = (
        f"{msg}\n\n"
        f"- 源文件：`{zip_path.name}`\n"
        f"- 转换：{converted}　保留原格式：{kept}\n"
        f"- 输出：`workspace/downloads/{fname}`\n"
    )
    return {
        "tool": tool_name,
        "arguments": args,
        "result": result,
        "reply": reply,
    }
