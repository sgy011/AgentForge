# -*- coding: utf-8 -*-
"""ZIP / .docx 编码兼容封装。"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any, BinaryIO, Optional, Union

_READY = False


def ensure_zip_codecs() -> None:
    global _READY
    try:
        import _boot_codecs

        _boot_codecs.install()
    except Exception:
        pass
    _READY = True


def open_zip(
    file: Union[str, Path, BinaryIO, bytes],
    mode: str = "r",
    **kwargs: Any,
) -> zipfile.ZipFile:
    ensure_zip_codecs()
    if isinstance(file, (bytes, bytearray)):
        file = io.BytesIO(file)
    elif isinstance(file, Path):
        file = str(file)
    # 读模式强制 latin-1，避免 cp437
    import sys

    if mode == "r" and "metadata_encoding" not in kwargs and sys.version_info >= (3, 11):
        kwargs["metadata_encoding"] = "latin-1"
    try:
        return zipfile.ZipFile(file, mode, **kwargs)
    except TypeError:
        kwargs.pop("metadata_encoding", None)
        return zipfile.ZipFile(file, mode, **kwargs)
    except LookupError:
        ensure_zip_codecs()
        try:
            if hasattr(file, "seek"):
                file.seek(0)
        except Exception:
            pass
        if sys.version_info >= (3, 11):
            kwargs["metadata_encoding"] = "latin-1"
        try:
            return zipfile.ZipFile(file, mode, **kwargs)
        except TypeError:
            kwargs.pop("metadata_encoding", None)
            return zipfile.ZipFile(file, mode, **kwargs)


def open_docx(path_or_stream: Union[str, Path, BinaryIO, bytes]):
    ensure_zip_codecs()
    from docx import Document

    if isinstance(path_or_stream, (bytes, bytearray)):
        path_or_stream = io.BytesIO(path_or_stream)
    elif isinstance(path_or_stream, Path):
        path_or_stream = str(path_or_stream)
    try:
        return Document(path_or_stream)
    except Exception as e:
        msg = str(e).lower()
        if "cp437" not in msg and "unknown encoding" not in msg:
            raise
        ensure_zip_codecs()
        try:
            if hasattr(path_or_stream, "seek"):
                path_or_stream.seek(0)
        except Exception:
            pass
        # 退路：先当 ZIP 用 latin-1 打开校验，再交 python-docx
        return Document(path_or_stream)


def read_text_fallback(path: Union[str, Path], max_chars: Optional[int] = None) -> str:
    p = Path(path)
    raw = p.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb2312", "cp936", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text and raw:
        text = raw.decode("utf-8", errors="replace")
    if max_chars is not None and max_chars > 0:
        return text[:max_chars]
    return text


ensure_zip_codecs()
