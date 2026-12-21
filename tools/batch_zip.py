# -*- coding: utf-8 -*-
"""多文件选择 → 打包 ZIP，便于批量处理。"""
from __future__ import annotations

import re
import time
import zipfile
from pathlib import Path
from typing import List, Union

from config import DOWNLOAD_DIR, UPLOAD_DIR, WORKSPACE
from services.codec_fix import ensure_zip_codecs, open_zip
from tools.file_utils import ensure_unique, public_result, resolve_local_path

ensure_zip_codecs()


def _safe_arcname(path: Path) -> str:
    name = path.name or "file"
    return re.sub(r"[\\/]+", "_", name)


def _resolve_under_workspace(path_or_name: str) -> Path:
    p = resolve_local_path(path_or_name)
    root = WORKSPACE.resolve()
    try:
        p.resolve().relative_to(root)
    except ValueError as e:
        raise ValueError(f"仅允许打包 workspace 内文件: {path_or_name}") from e
    return p


def make_batch_zip(
    file_paths: Union[List[str], str, None] = None,
    zip_name: str = "",
) -> dict:
    """
    将若干本地文件打成 ZIP，写入 workspace/downloads。
    file_paths: 路径列表，或换行/逗号分隔的字符串。
    """
    raw = file_paths
    paths: List[str] = []
    if isinstance(raw, str):
        text = raw.replace("，", ",").replace(";", ",").replace("\n", ",")
        paths = [x.strip() for x in text.split(",") if x.strip()]
    elif isinstance(raw, (list, tuple)):
        paths = [str(x).strip() for x in raw if str(x).strip()]

    if not paths:
        raise ValueError("请提供要打包的文件路径（可多选）")

    files: List[Path] = []
    for item in paths:
        p = _resolve_under_workspace(item)
        if not p.is_file():
            raise FileNotFoundError(f"不是文件: {item}")
        files.append(p)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = (zip_name or "").strip() or f"batch_{stamp}"
    base = re.sub(r"[^\w.\u4e00-\u9fff\-]+", "_", Path(base).stem) or f"batch_{stamp}"
    out = ensure_unique(DOWNLOAD_DIR / f"{base}.zip")

    with open_zip(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        used = set()
        for p in files:
            arc = _safe_arcname(p)
            if arc in used:
                arc = f"{p.stem}_{len(used)}{p.suffix}"
            used.add(arc)
            zf.write(p, arcname=arc)

    result = public_result(out)
    result.update(
        {
            "count": len(files),
            "members": [p.name for p in files],
            "message": f"已打包 {len(files)} 个文件为 ZIP，可用于批量处理",
        }
    )
    return result


def save_uploads_only(file_storage_list) -> dict:
    """仅保存上传文件（不打包 ZIP），供前端「直接上传原文件」模式使用。"""
    if not file_storage_list:
        raise ValueError("未选择文件")
    saved: List[Path] = []
    for f in file_storage_list:
        if not f or not getattr(f, "filename", None):
            continue
        raw_name = Path(f.filename).name
        name = raw_name
        if not any("\u4e00" <= c <= "\u9fff" for c in raw_name):
            from werkzeug.utils import secure_filename

            name = secure_filename(raw_name) or f"upload_{int(time.time()) % 100000}"
        dest = UPLOAD_DIR / name
        if dest.exists():
            # 后缀用十六进制，与前端 normalizeAttachName 的 _[0-9a-f]{5,8} 规则一致，
            # 避免界面出现「原名_467997」这种去不掉后缀的展示
            import uuid as _uuid

            dest = UPLOAD_DIR / f"{Path(name).stem}_{_uuid.uuid4().hex[:6]}{Path(name).suffix}"
        f.save(str(dest))
        saved.append(dest)
    if not saved:
        raise ValueError("没有有效文件")
    return {
        "ok": True,
        "batched": False,
        "count": len(saved),
        "files": [{"filename": p.name, "path": str(p.resolve()), "size": p.stat().st_size} for p in saved],
        "message": f"已上传 {len(saved)} 个文件",
    }


def save_uploads_and_zip(file_storage_list, zip_name: str = "") -> dict:
    """接收上传文件列表（需有 .filename / .save(path)，如 FastAPI _UploadAdapter）：逐个写入 uploads，再打成 ZIP。"""
    if not file_storage_list:
        raise ValueError("未选择文件")

    saved: List[Path] = []
    for f in file_storage_list:
        if not f or not getattr(f, "filename", None):
            continue
        raw_name = Path(f.filename).name
        name = raw_name
        if not any("\u4e00" <= c <= "\u9fff" for c in raw_name):
            from werkzeug.utils import secure_filename

            name = secure_filename(raw_name) or f"upload_{int(time.time()) % 100000}"
        dest = UPLOAD_DIR / name
        if dest.exists():
            dest = UPLOAD_DIR / f"{Path(name).stem}_{int(time.time() * 1000) % 1000000}{Path(name).suffix}"
        f.save(str(dest))
        saved.append(dest)

    if not saved:
        raise ValueError("没有有效文件")

    if len(saved) == 1:
        p = saved[0]
        return {
            "ok": True,
            "batched": False,
            "count": 1,
            "filename": p.name,
            "path": str(p.resolve()),
            "size": p.stat().st_size,
            "files": [{"filename": p.name, "path": str(p.resolve())}],
            "message": "已上传 1 个文件",
        }

    zipped = make_batch_zip([str(p) for p in saved], zip_name=zip_name or "batch_upload")
    return {
        "ok": True,
        "batched": True,
        "count": len(saved),
        "filename": zipped["filename"],
        "path": zipped["download_path"],
        "download_path": zipped["download_path"],
        "size": zipped["size"],
        "files": [{"filename": p.name, "path": str(p.resolve())} for p in saved],
        "members": zipped.get("members") or [],
        "message": zipped.get("message") or f"已上传并打包 {len(saved)} 个文件",
    }
