# -*- coding: utf-8 -*-
"""附件内容审核（阶段 3 · P2-6）。

补上审核链路的最后一块：此前只审「标题 / 正文 / 链接 / 附件名」，
附件**内部**的文本（ZIP 里的 md、docx 正文、csv 内容…）可以绕开审核。

本模块做「零依赖文本抽取 + 复用社区词表判定」：

支持抽取
    .txt .md .markdown .csv .tsv .json .log .py .js .ts .html .htm .xml .yml .yaml .ini .cfg .sql
    .docx（解压 word/document.xml 去标签）
    .xlsx（解压 xl/sharedStrings.xml 去标签）
    .pptx（解压 ppt/slides/*.xml 去标签）
    .pdf （本地有 pypdf 则抽取，否则跳过并记录 skipped）
    .zip （遍历其中的可读文本条目，含嵌套一层）

安全设计
    - 只读前 N 字节（默认 4MB / 条目），防超大文件拖死进程
    - ZIP 解压限制「条目数 200 / 单条目 4MB / 总解压 20MB」，防 zip bomb
    - 图片 / 二进制不 OCR、不解析，直接 skipped（避免误判与性能问题）
    - 不落原文：命中信息交给 content_moderation 脱敏审计
"""
from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from services import content_moderation

MAX_READ_BYTES = int(os.getenv("AGENT_ATTACH_SCAN_MAX_BYTES", str(4 * 1024 * 1024)))
ZIP_MAX_ENTRIES = int(os.getenv("AGENT_ATTACH_ZIP_MAX_ENTRIES", "200"))
ZIP_MAX_TOTAL = int(os.getenv("AGENT_ATTACH_ZIP_MAX_TOTAL", str(20 * 1024 * 1024)))
ZIP_MAX_DEPTH = int(os.getenv("AGENT_ATTACH_ZIP_MAX_DEPTH", "1"))

_TEXT_EXT = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".py", ".js",
    ".ts", ".jsx", ".tsx", ".html", ".htm", ".xml", ".yml", ".yaml", ".ini",
    ".cfg", ".conf", ".sql", ".sh", ".bat", ".java", ".c", ".cpp", ".go",
    ".rs", ".rb", ".php", ".vue", ".css",
}
_OOXML_EXT = {".docx": "word/document.xml", ".xlsx": "xl/sharedStrings.xml"}

EXTRACT_ENABLED = (os.getenv("AGENT_ATTACH_EXTRACT", "1").strip().lower()
                   not in ("0", "false", "no", "off"))


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "utf-16", "gb18030", "latin-1"):
        try:
            return raw.decode(enc, "ignore")
        except Exception:
            continue
    return ""


def _strip_xml(raw: bytes) -> str:
    import re

    txt = _decode(raw)
    txt = re.sub(r"<[^>]{0,2000}>", " ", txt)
    return txt


def extract_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(path))
        out: List[str] = []
        for page in reader.pages[:40]:
            try:
                out.append(page.extract_text() or "")
            except Exception:
                continue
        return "\n".join(out)
    except Exception:
        return ""


def _extract_xlsx_openpyxl(raw: bytes) -> str:
    """用 openpyxl 读出单元格文本（含数字与公式结果）。

    sharedStrings.xml 只有共享字符串，纯数字表格会抽成空——
    这是「上传 Excel 后问不出内容」的常见原因。openpyxl 缺失时静默返回空，
    由调用方退回 zipfile 方案。
    """
    try:
        from openpyxl import load_workbook  # type: ignore
    except Exception:  # noqa: BLE001
        return ""

    try:
        wb = load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    except Exception:  # noqa: BLE001
        return ""

    chunks: List[str] = []
    try:
        for ws in wb.worksheets:
            rows: List[str] = []
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), 1):
                cells = [
                    ("" if c is None else str(c)).strip()
                    for c in row
                    if c is not None and str(c).strip() != ""
                ]
                if cells:
                    rows.append(" | ".join(cells))
                if r_idx >= 200 or sum(len(x) for x in rows) > MAX_READ_BYTES:
                    break
            if rows:
                chunks.append(f"## 工作表 {ws.title}\n" + "\n".join(rows))
            if sum(len(x) for x in chunks) > MAX_READ_BYTES:
                break
    except Exception:  # noqa: BLE001
        return "\n".join(chunks)
    finally:
        try:
            wb.close()
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(chunks)


def extract_from_bytes(name: str, raw: bytes, depth: int = 0) -> Tuple[str, str]:
    """返回 (抽取到的文本, 状态)。状态 ∈ ok|skipped|unsupported。"""
    ext = Path(name).suffix.lower()
    raw = raw[:MAX_READ_BYTES]

    if ext in _TEXT_EXT:
        return _decode(raw), "ok"

    if ext == ".xlsx":
        # 先用 openpyxl 还原单元格（含数字/公式结果），失败再退回 sharedStrings
        text = _extract_xlsx_openpyxl(raw)
        if text:
            return text, "ok"

    if ext in _OOXML_EXT:
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                target = _OOXML_EXT[ext]
                if target in zf.namelist():
                    return _strip_xml(zf.read(target)[:MAX_READ_BYTES]), "ok"
                # xlsx 也可能只有 inline strings
                parts = [n for n in zf.namelist() if n.endswith(".xml")][:5]
                return " ".join(_strip_xml(zf.read(n)[:MAX_READ_BYTES // 5]) for n in parts), "ok"
        except Exception:
            return "", "skipped"

    if ext == ".pptx":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                slides = [n for n in zf.namelist() if n.startswith("ppt/slides/slide")][:30]
                return " ".join(_strip_xml(zf.read(n)[:MAX_READ_BYTES // 10]) for n in slides), "ok"
        except Exception:
            return "", "skipped"

    if ext == ".pdf":
        # PDF 需要真实文件路径才能解析（extract_pdf），内存 bytes 走不通，
        # 交由调用方 scan_file 处理
        return "", "skipped"

    if ext in (".zip", ".rar", ".7z", ".tar", ".gz"):
        if ext != ".zip" or depth >= ZIP_MAX_DEPTH:
            return "", "skipped"
        return _scan_zip(raw, depth), "ok"

    return "", "skipped"


def _scan_zip(raw: bytes, depth: int) -> str:
    out: List[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            infos = zf.infolist()[:ZIP_MAX_ENTRIES]
            total = 0
            for info in infos:
                if info.is_dir():
                    continue
                if info.file_size > MAX_READ_BYTES:
                    continue
                total += info.file_size
                if total > ZIP_MAX_TOTAL:
                    break
                inner = Path(info.filename).name
                if Path(inner).suffix.lower() not in (_TEXT_EXT | set(_OOXML_EXT) | {".pptx"}):
                    continue
                try:
                    data = zf.read(info)[:MAX_READ_BYTES]
                except Exception:
                    continue
                text, _ = extract_from_bytes(inner, data, depth + 1)
                if text:
                    out.append(f"[{info.filename}] {text[:20000]}")
    except Exception:
        return ""
    return "\n".join(out)


_EXTRACT_CACHE: Dict[str, Tuple[float, str]] = {}


def extract_text(path: Path, filename: str = "") -> str:
    """抽取文件文本。带 mtime 缓存，避免同一文件重复解压。"""
    try:
        st = path.stat()
        key = str(path)
        cached = _EXTRACT_CACHE.get(key)
        if cached and cached[0] == st.st_mtime:
            return cached[1]
    except Exception:
        st = None

    name = filename or path.name
    ext = Path(name).suffix.lower()
    text = ""
    try:
        if ext == ".pdf":
            text = extract_pdf(path)
        else:
            with open(path, "rb") as f:
                raw = f.read(MAX_READ_BYTES)
            text, _ = extract_from_bytes(name, raw)
    except Exception:
        text = ""

    if st is not None and len(_EXTRACT_CACHE) < 500:
        _EXTRACT_CACHE[str(path)] = (st.st_mtime, text)
    return text


def scan_file(path: Path, filename: str = "", scene: str = "attachment",
              uid=None) -> Optional[dict]:
    """扫描单个附件。

    返回 None = 放行；返回 dict = 命中，结构与 content_moderation.guard 一致，
    调用方可直接 `return _j(blocked, 400)`。
    """
    if not EXTRACT_ENABLED or not content_moderation.is_enabled():
        return None
    p = Path(path)
    if not p.is_file():
        return None
    text = extract_text(p, filename or p.name)
    if not text or not text.strip():
        return None
    hit = content_moderation.guard([text[:200000]], scene=scene, uid=uid)
    if hit:
        hit["where"] = "attachment"
        if isinstance(hit.get("error"), str):
            hit["error"] = f"附件内容不合规：{hit['error']}"
    return hit


def scan_many(paths: List[Tuple[Path, str]], scene: str = "attachment", uid=None) -> Optional[dict]:
    for p, name in paths or []:
        hit = scan_file(p, name, scene=scene, uid=uid)
        if hit:
            return hit
    return None
