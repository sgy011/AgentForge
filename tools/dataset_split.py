"""数据集划分：train/val/test（vendor.dataset_tools，独立部署无需原站）。"""
from __future__ import annotations

import io
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Optional

from config import DOWNLOAD_DIR
from services.codec_fix import open_zip
from tools.file_utils import ensure_unique, public_result, resolve_local_path, safe_stem

_IMG = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}




def _parse_ratios(requirement: str = "", train: float = 0.8, val: float = 0.2, test: float = 0.0):
    text = requirement or ""
    # 8:1:1 / 80/10/10 / train0.8 val0.1 test0.1
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*[:：/]\s*(\d+(?:\.\d+)?)\s*[:：/]\s*(\d+(?:\.\d+)?)",
        text,
    )
    if m:
        a, b, c = float(m.group(1)), float(m.group(2)), float(m.group(3))
        s = a + b + c
        if s > 0:
            if s > 1.5:  # 看作份数或百分数
                return a / s, b / s, c / s
            return a, b, c
    m2 = re.search(
        r"train\s*[=:：]?\s*(\d+(?:\.\d+)?).*?val\s*[=:：]?\s*(\d+(?:\.\d+)?).*?test\s*[=:：]?\s*(\d+(?:\.\d+)?)",
        text,
        re.I | re.S,
    )
    if m2:
        a, b, c = float(m2.group(1)), float(m2.group(2)), float(m2.group(3))
        s = a + b + c
        if s > 1.5:
            return a / s, b / s, c / s
        return a, b, c
    return float(train), float(val), float(test)


def _find_zip(file_path: str = "", requirement: str = "") -> Path:
    raw = (file_path or "").strip()
    if raw:
        try:
            return resolve_local_path(raw)
        except Exception:
            pass
    # 从话术里抽路径/文件名
    blob = f"{raw} {requirement}"
    m = re.search(r"([^\s\"'<>]+\.zip)", blob, re.I)
    if m:
        try:
            return resolve_local_path(m.group(1))
        except Exception:
            name = Path(m.group(1).replace("\\", "/")).name
            try:
                return resolve_local_path(name)
            except Exception:
                pass
    # uploads 最新 zip
    from config import UPLOAD_DIR

    cands = sorted(
        [p for p in UPLOAD_DIR.glob("*.zip") if p.is_file()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if cands:
        return cands[0]
    raise FileNotFoundError("请先上传要划分的数据集 zip")


def _split_images_only(root: Path, train: float, val: float, test: float, seed: int) -> bytes:
    """无标注时：仅按图片划分到 train/val/test 目录。"""
    import random

    imgs = [
        p
        for p in root.rglob("*")
        if p.is_file()
        and p.suffix.lower() in _IMG
        and "__MACOSX" not in p.as_posix()
        and not p.name.startswith(".")
    ]
    if not imgs:
        raise ValueError("ZIP 内未找到图片，无法划分")
    rng = random.Random(int(seed))
    arr = list(imgs)
    rng.shuffle(arr)
    n = len(arr)
    s = train + val + test
    if abs(s - 1.0) > 0.02:
        raise ValueError("train/val/test 比例之和需为 1")
    n_train = int(round(n * train))
    n_val = int(round(n * val))
    if n_train + n_val > n:
        n_val = max(0, n - n_train)
    n_test = n - n_train - n_val
    if test == 0:
        n_test = 0
        n_val = n - n_train
    splits = {
        "train": arr[:n_train],
        "val": arr[n_train : n_train + n_val],
        "test": arr[n_train + n_val : n_train + n_val + n_test],
    }
    buf = io.BytesIO()
    with open_zip(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for split, files in splits.items():
            for p in files:
                arc = f"{split}/{p.name}"
                zf.write(p, arcname=arc)
    return buf.getvalue()


def split_dataset(
    file_path: str = "",
    train: float = 0.8,
    val: float = 0.2,
    test: float = 0.0,
    seed: int = 42,
    in_format: str = "auto",
    out_format: str = "yolo",
    requirement: str = "",
    name: str = "",
) -> dict:
    """
    将上传的数据集 ZIP 按 train/val/test 划分并打包下载。
    支持 YOLO/COCO/VOC 标注包；纯图片包也会按比例分到 train/val/test 目录。
    requirement 可写比例，如「8:1:1」「0.8/0.1/0.1」。
    """
    src = _find_zip(file_path, requirement)
    if src.suffix.lower() != ".zip":
        raise ValueError("仅支持 .zip 数据集")
    tr, va, te = _parse_ratios(requirement, train, val, test)
    seed = int(seed or 42)
    in_fmt = (in_format or "auto").strip().lower()
    out_fmt = (out_format or "yolo").strip().lower()
    if out_fmt not in ("yolo", "coco", "voc"):
        out_fmt = "yolo"

    from vendor.dataset_tools import (  # type: ignore
        build_output_zip,
        collect_items,
        detect_annotation_format,
        safe_unzip_bytes,
        split_items,
    )

    tmp = Path(tempfile.mkdtemp(prefix="split_ds_"))
    try:
        safe_unzip_bytes(src.read_bytes(), tmp)
        detected = detect_annotation_format(tmp)
        use_fmt = detected if in_fmt == "auto" else in_fmt

        counts = {"train": 0, "val": 0, "test": 0}
        mode = "annotated"

        if use_fmt in ("yolo", "coco", "voc"):
            items = collect_items(tmp, in_format=use_fmt)
            if not items:
                # 回退纯图片
                payload = _split_images_only(tmp, tr, va, te, seed)
                mode = "images_only"
                # recount from payload
                with open_zip(io.BytesIO(payload), "r") as zf:
                    for n in zf.namelist():
                        top = n.replace("\\", "/").split("/", 1)[0]
                        if top in counts:
                            counts[top] += 1
            else:
                splits = split_items(items, tr, va, te, seed=seed)
                for k, v in splits.items():
                    counts[k] = len(v)
                payload = build_output_zip(
                    tmp, splits, out_format=out_fmt, in_format=use_fmt
                )
        else:
            payload = _split_images_only(tmp, tr, va, te, seed)
            mode = "images_only"
            with open_zip(io.BytesIO(payload), "r") as zf:
                for n in zf.namelist():
                    top = n.replace("\\", "/").split("/", 1)[0]
                    if top in counts:
                        counts[top] += 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    stem = (name or "").strip() or f"{safe_stem(src.name)}_split"
    stem = safe_stem(stem, fallback="dataset_split")
    out = ensure_unique(DOWNLOAD_DIR / f"{stem}.zip")
    out.write_bytes(payload)
    result = public_result(out)
    result.update(
        {
            "ok": True,
            "mode": mode,
            "detected_format": detected,
            "in_format": use_fmt if mode == "annotated" else "images",
            "out_format": out_fmt if mode == "annotated" else "folders",
            "ratios": {"train": tr, "val": va, "test": te},
            "counts": counts,
            "source": src.name,
            "message": (
                f"已划分 `{src.name}` → train {counts['train']} / val {counts['val']} / "
                f"test {counts['test']}；输出 `workspace/downloads/{out.name}`"
            ),
        }
    )
    return result
