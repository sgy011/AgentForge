# -*- coding: utf-8 -*-
"""社区 ZIP / 说明文档 README 提取（独立副本，不依赖主站）。"""
from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path, PurePosixPath
from typing import Optional, Tuple

MAX_README_BYTES = 256 * 1024
_MAX_ZIP_MB = max(8, int(os.getenv("COMMUNITY_EXTRACT_ZIP_MAX_MB", "500")))
MAX_EXTRACT_ZIP_BYTES = max(
    8 * 1024 * 1024,
    int(os.getenv("COMMUNITY_EXTRACT_ZIP_MAX_BYTES", str(_MAX_ZIP_MB * 1024 * 1024))),
)
MAX_README_SCAN_ENTRIES = max(500, int(os.getenv("COMMUNITY_README_SCAN_ENTRIES", "8000")))

_SKIP_ZIP_DIR_NAMES = frozenset(
    {
        "__macosx",
        "node_modules",
        ".git",
        ".svn",
        ".hg",
        ".venv",
        "venv",
        "env",
        "dist",
        "build",
        "target",
        ".idea",
        ".vscode",
        "__pycache__",
        ".next",
        "coverage",
        ".pytest_cache",
        ".mypy_cache",
        "vendor",
    }
)

_README_PRIORITY = {
    "readme.md": 0,
    "readme.markdown": 1,
    "readme.txt": 2,
    "readme": 3,
    "readme.cn.md": 4,
    "readme.zh-cn.md": 4,
}


def _decode_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb2312", "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _name_priority(filename: str) -> int:
    key = filename.lower()
    if key in _README_PRIORITY:
        return _README_PRIORITY[key]
    if key.endswith(".md") and "readme" in key:
        return 5
    if key.endswith(".markdown") and "readme" in key:
        return 6
    if "readme" in key:
        return 7
    return 99


def _entry_score(zip_path: str) -> Tuple[int, int, int]:
    p = PurePosixPath(zip_path.replace("\\", "/"))
    depth = max(0, len(p.parts) - 1)
    return (depth, _name_priority(p.name), len(zip_path))


def _zip_path_skipped(path: str) -> bool:
    parts = [p.lower() for p in PurePosixPath(path.replace("\\", "/")).parts if p and p != "."]
    return any(p in _SKIP_ZIP_DIR_NAMES for p in parts)


def find_readme_in_zip(file_obj) -> Tuple[Optional[str], Optional[str]]:
    try:
        from services.codec_fix import open_zip

        with open_zip(file_obj, "r") as zf:
            best: Optional[Tuple[Tuple[int, int, int], str, zipfile.ZipInfo]] = None
            scanned = 0
            for info in zf.infolist():
                scanned += 1
                if scanned > MAX_README_SCAN_ENTRIES:
                    break
                if info.is_dir() or info.file_size > MAX_README_BYTES:
                    continue
                name = info.filename.replace("\\", "/").lstrip("./")
                if not name or name.startswith("__MACOSX/") or _zip_path_skipped(name):
                    continue
                base = PurePosixPath(name).name
                if _name_priority(base) >= 99:
                    continue
                score = _entry_score(name)
                if best is None or score < best[0]:
                    best = (score, name, info)
                    if score[0] == 0 and score[1] == 0:
                        break
            if not best:
                return None, None
            _, path, info = best
            with zf.open(info, "r") as fp:
                raw = fp.read(MAX_README_BYTES + 1)
            if len(raw) > MAX_README_BYTES:
                raw = raw[:MAX_README_BYTES]
            return _decode_text(raw).strip(), path
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return None, None


def find_readme_in_zip_bytes(data: bytes) -> Tuple[Optional[str], Optional[str]]:
    if not data:
        return None, None
    return find_readme_in_zip(io.BytesIO(data))


def extract_readme_from_zip_path(path: Path) -> Tuple[Optional[str], Optional[str]]:
    size = path.stat().st_size
    if size > MAX_EXTRACT_ZIP_BYTES:
        return None, None
    with open(path, "rb") as f:
        return find_readme_in_zip(f)


def read_readme_upload(file_storage) -> Tuple[Optional[str], Optional[str]]:
    if not file_storage or not getattr(file_storage, "filename", None):
        return None, None
    name = Path(file_storage.filename).name
    raw = file_storage.read(MAX_README_BYTES + 1)
    if len(raw) > MAX_README_BYTES:
        raw = raw[:MAX_README_BYTES]
    return _decode_text(raw).strip(), name
