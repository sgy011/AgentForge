"""图片格式转换 / 修复 / 数据增强（本地，无女娲）；支持 ZIP 内批量。"""
from __future__ import annotations

import io
import random
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageEnhance, ImageOps

from config import DOWNLOAD_DIR
from services.codec_fix import open_zip
from tools.file_utils import ensure_unique, public_result, resolve_local_path, save_bytes, safe_stem

ALLOWED = {"png", "jpg", "jpeg", "gif", "bmp", "tiff", "tif", "webp", "ico"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".ico"}
PIL_MAP = {
    "jpg": "JPEG",
    "jpeg": "JPEG",
    "png": "PNG",
    "webp": "WEBP",
    "bmp": "BMP",
    "gif": "GIF",
    "tif": "TIFF",
    "tiff": "TIFF",
    "ico": "ICO",
}


def _parse_requirement(text: str) -> Dict[str, Any]:
    t = (text or "").strip().lower()
    raw = text or ""
    fmt = "png"
    for cand in ("png", "jpg", "jpeg", "webp", "bmp", "gif", "tiff", "tif", "ico"):
        if re.search(rf"(?:转成|转换为?|to\s+|格式[为是]?)\s*{cand}\b", t) or t == cand:
            fmt = "jpg" if cand == "jpeg" else cand
            break
    if any(k in raw for k in ("数据增强", "图像增强", "图片增强", "样本增强")) or "augment" in t:
        mode = "augment"
        if not re.search(r"(转成|转换为?|to\s+|格式)", t):
            fmt = "jpg"
    elif "修复" in raw or "repair" in t:
        mode = "repair"
    else:
        mode = "convert"
    q = None
    m = re.search(r"质量\s*[=:：]?\s*(\d{1,3})", t)
    if m:
        q = max(1, min(100, int(m.group(1))))
    n = 5
    m2 = re.search(r"(?:增强|生成|每张)\s*(\d{1,2})\s*(?:张|份|个|倍)", raw)
    if m2:
        n = max(2, min(12, int(m2.group(1))))
    return {"output_format": fmt, "mode": mode, "quality": q, "aug_count": n}


def _auto_quality(fmt: str, mode: str) -> float:
    if fmt in ("jpg", "jpeg"):
        return 90.0 if mode == "repair" else 85.0
    if fmt == "webp":
        return 92.0 if mode == "repair" else 85.0
    return 85.0


def _as_rgb(img: Image.Image, fill=(128, 128, 128)) -> Image.Image:
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA"):
        bg = Image.new("RGB", img.size, fill)
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return img.convert("RGB")


def _repair(img: Image.Image) -> Image.Image:
    img = ImageOps.exif_transpose(img)
    if img.mode == "P":
        img = img.convert("RGBA")
    try:
        if img.mode == "RGBA":
            r, g, b, a = img.split()
            rgb = ImageOps.autocontrast(Image.merge("RGB", (r, g, b)), cutoff=1)
            r, g, b = rgb.split()
            img = Image.merge("RGBA", (r, g, b, a))
        elif img.mode in ("RGB", "L"):
            img = ImageOps.autocontrast(img, cutoff=1)
        else:
            img = ImageOps.autocontrast(img.convert("RGB"), cutoff=1)
    except Exception:
        pass
    return ImageEnhance.Sharpness(img).enhance(1.12)


def _center_crop(img: Image.Image, ratio: float = 0.85) -> Image.Image:
    w, h = img.size
    nw, nh = max(1, int(w * ratio)), max(1, int(h * ratio))
    left = (w - nw) // 2
    top = (h - nh) // 2
    return img.crop((left, top, left + nw, top + nh)).resize((w, h), Image.Resampling.BICUBIC)


def _augment_variants(img: Image.Image, count: int = 5) -> List[Tuple[str, Image.Image]]:
    """为单张图生成若干增强变体（含原图）。"""
    base = ImageOps.exif_transpose(img)
    base = _as_rgb(base)
    count = max(2, min(12, int(count or 5)))
    rng = random.Random(hash(base.size) % (2**31))

    ops: List[Tuple[str, Any]] = [
        ("orig", lambda im: im.copy()),
        ("hflip", ImageOps.mirror),
        ("vflip", ImageOps.flip),
        ("rot15", lambda im: im.rotate(15, expand=True, fillcolor=(128, 128, 128))),
        ("rot-15", lambda im: im.rotate(-15, expand=True, fillcolor=(128, 128, 128))),
        ("rot30", lambda im: im.rotate(30, expand=True, fillcolor=(128, 128, 128))),
        ("bright", lambda im: ImageEnhance.Brightness(im).enhance(1.25)),
        ("dark", lambda im: ImageEnhance.Brightness(im).enhance(0.75)),
        ("contrast", lambda im: ImageEnhance.Contrast(im).enhance(1.35)),
        ("sharp", lambda im: ImageEnhance.Sharpness(im).enhance(1.6)),
        ("crop85", lambda im: _center_crop(im, 0.85)),
        ("color", lambda im: ImageEnhance.Color(im).enhance(1.4)),
    ]
    preferred = ["orig", "hflip", "rot15", "bright", "crop85", "contrast", "rot-15", "dark"]
    chosen: List[str] = []
    for name in preferred:
        if name not in chosen and any(n == name for n, _ in ops):
            chosen.append(name)
        if len(chosen) >= count:
            break
    while len(chosen) < count:
        name = ops[rng.randrange(len(ops))][0]
        if name not in chosen:
            chosen.append(name)

    op_map = {n: fn for n, fn in ops}
    out: List[Tuple[str, Image.Image]] = []
    for name in chosen[:count]:
        try:
            out.append((name, op_map[name](base)))
        except Exception:
            continue
    if not out:
        out.append(("orig", base.copy()))
    return out


def _encode_image(
    img: Image.Image,
    *,
    fmt: str,
    mode: str,
    quality: Optional[int],
) -> bytes:
    if (mode or "").lower() == "repair":
        img = _repair(img)
    pil_fmt = PIL_MAP[fmt]
    q = quality if quality is not None else _auto_quality(fmt, (mode or "convert").lower())
    buf = io.BytesIO()
    save_kwargs: Dict[str, Any] = {}
    work = img
    if pil_fmt in ("JPEG", "WEBP"):
        work = _as_rgb(img)
        save_kwargs["quality"] = int(q)
        if pil_fmt == "JPEG":
            save_kwargs["optimize"] = True
    elif work.mode == "P":
        work = work.convert("RGBA")
    work.save(buf, format=pil_fmt, **save_kwargs)
    return buf.getvalue()


def convert_zip_images(
    file_path: str,
    output_format: str = "jpg",
    mode: str = "convert",
    quality: Optional[int] = None,
    requirement: str = "",
    zip_name: str = "",
    aug_count: int = 5,
) -> dict:
    """
    ZIP 批量图片处理：
    - convert/repair：不符目标格式的转换；已是目标格式的保留
    - augment：对每张可读图片生成多份增强样本，打回新 ZIP
    """
    if requirement:
        parsed = _parse_requirement(requirement)
        output_format = parsed["output_format"] or output_format
        mode = parsed["mode"] or mode
        aug_count = int(parsed.get("aug_count") or aug_count)
        if parsed.get("quality") is not None:
            quality = parsed["quality"]

    fmt = (output_format or "jpg").strip().lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in ALLOWED:
        raise ValueError(f"不支持的格式: {fmt}，可选: {sorted(ALLOWED)}")
    mode = (mode or "convert").strip().lower()

    src = resolve_local_path(file_path)
    if src.suffix.lower() != ".zip":
        raise ValueError(f"不是 ZIP 文件: {src.name}")

    target_suf = {f".{fmt}"}
    if fmt == "jpg":
        target_suf.add(".jpeg")

    converted = 0
    kept = 0
    skipped = 0
    augmented = 0
    errors: List[str] = []
    members: List[str] = []

    tag = "aug" if mode == "augment" else ("repair" if mode == "repair" else fmt)
    out_name = (zip_name or "").strip() or f"{safe_stem(src.name)}_{tag}"
    out_name = safe_stem(out_name, fallback=f"batch_{tag}")
    out_zip = ensure_unique(DOWNLOAD_DIR / f"{out_name}.zip")

    with open_zip(src, "r") as zin, open_zip(
        out_zip, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            if info.is_dir():
                continue
            name = info.filename
            base = Path(name.replace("\\", "/")).name
            if base.startswith(".") or name.startswith("__MACOSX/"):
                skipped += 1
                continue
            data = zin.read(info)
            suffix = Path(base).suffix.lower()
            parent = str(Path(name.replace("\\", "/")).parent).replace("\\", "/")
            stem = safe_stem(base, fallback="image")

            def _arc(new_base: str) -> str:
                return new_base if parent in (".", "") else f"{parent}/{new_base}"

            if suffix not in IMAGE_SUFFIXES:
                if mode != "augment":
                    zout.writestr(name, data)
                skipped += 1
                continue

            try:
                img = Image.open(io.BytesIO(data))
                img.load()
            except Exception as e:
                errors.append(f"{base}: {e}")
                if mode != "augment":
                    zout.writestr(name, data)
                skipped += 1
                continue

            if mode == "augment":
                variants = _augment_variants(img, aug_count)
                for idx, (_tag_name, vim) in enumerate(variants, start=1):
                    try:
                        encoded = _encode_image(
                            vim, fmt=fmt, mode="convert", quality=quality
                        )
                        # e.g. 1_aug1.jpg, 2_aug1.jpg
                        new_name = _arc(f"{stem}_aug{idx}.{fmt}")
                        zout.writestr(new_name, encoded)
                        members.append(new_name)
                        augmented += 1
                    except Exception as e:
                        errors.append(f"{base}/aug{idx}: {e}")
                converted += 1
                continue

            if suffix in target_suf and mode != "repair":
                new_name = _arc(f"{stem}.{fmt}")
                zout.writestr(new_name, data)
                members.append(new_name)
                kept += 1
                continue

            try:
                encoded = _encode_image(img, fmt=fmt, mode=mode or "convert", quality=quality)
                new_name = _arc(f"{stem}.{fmt}")
                zout.writestr(new_name, encoded)
                members.append(new_name)
                converted += 1
            except Exception as e:
                errors.append(f"{base}: {e}")
                skipped += 1
                continue

    total_ok = augmented if mode == "augment" else converted + kept
    if total_ok == 0:
        if out_zip.exists():
            out_zip.unlink(missing_ok=True)
        raise ValueError(
            f"ZIP 内未找到可处理图片。跳过 {skipped} 项。"
            + (f" 错误: {errors[:3]}" if errors else "")
        )

    result = public_result(out_zip)
    if mode == "augment":
        msg = (
            f"已完成数据增强：源图 {converted} 张 → 生成 {augmented} 张样本"
            f"（翻转/旋转/亮度/对比度/裁剪等），格式 {fmt}；"
            f"跳过 {skipped}；输出 `workspace/downloads/{out_zip.name}`"
        )
    else:
        msg = (
            f"ZIP 图片已处理：转换 {converted} 张 → {fmt}，保留已是 {fmt} 的 {kept} 张；"
            f"输出 workspace/downloads/{out_zip.name}"
        )
    result.update(
        {
            "output_format": fmt,
            "mode": mode,
            "converted": converted,
            "kept": kept,
            "skipped": skipped,
            "augmented": augmented,
            "aug_count": aug_count if mode == "augment" else None,
            "members": members[:80],
            "errors": errors[:10],
            "source_zip": str(src),
            "message": msg,
        }
    )
    return result


def convert_image(
    file_path: str,
    output_format: str = "png",
    mode: str = "convert",
    quality: Optional[int] = None,
    requirement: str = "",
) -> dict:
    """
    图片处理：格式转换 / 修复 / 数据增强。
    file_path 为 .zip 时批量处理并输出新 ZIP。
    requirement 示例：「转成 jpg」「修复并转 webp」「数据增强，每张 5 份」。
    """
    src = resolve_local_path(file_path)
    parsed = _parse_requirement(requirement) if requirement else {}
    if requirement:
        output_format = parsed.get("output_format") or output_format
        mode = parsed.get("mode") or mode
        if parsed.get("quality") is not None:
            quality = parsed["quality"]
    mode = (mode or "convert").strip().lower()
    aug_count = int(parsed.get("aug_count") or 5)

    if src.suffix.lower() == ".zip":
        default_fmt = "jpg"
        if requirement:
            default_fmt = parsed.get("output_format") or default_fmt
        elif output_format and output_format.strip().lower() not in ("", "png"):
            default_fmt = output_format
        return convert_zip_images(
            file_path=str(src),
            output_format=default_fmt,
            mode=mode,
            quality=quality,
            requirement=requirement,
            aug_count=aug_count,
        )

    fmt = (output_format or "png").strip().lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in ALLOWED:
        raise ValueError(f"不支持的格式: {fmt}，可选: {sorted(ALLOWED)}")

    img = Image.open(src)
    img.load()

    if mode == "augment":
        out_zip = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(src.name)}_aug.zip")
        members: List[str] = []
        with open_zip(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for idx, (_tag_name, vim) in enumerate(
                _augment_variants(img, aug_count), start=1
            ):
                encoded = _encode_image(vim, fmt=fmt, mode="convert", quality=quality)
                name = f"{safe_stem(src.name)}_aug{idx}.{fmt}"
                zout.writestr(name, encoded)
                members.append(name)
        result = public_result(out_zip)
        result.update(
            {
                "output_format": fmt,
                "mode": "augment",
                "augmented": len(members),
                "members": members,
                "message": (
                    f"已对 `{src.name}` 做数据增强，生成 {len(members)} 张；"
                    f"输出 `workspace/downloads/{out_zip.name}`"
                ),
            }
        )
        return result

    # convert/repair: keep stem, change extension only (e.g. 1.jpg → 1.png)
    stem = safe_stem(src.name)
    if mode == "repair":
        out_name = f"{stem}_repair.{fmt}"
    else:
        out_name = f"{stem}.{fmt}"
    encoded = _encode_image(img, fmt=fmt, mode=mode or "convert", quality=quality)
    out = save_bytes(encoded, out_name, default_ext=f".{fmt}")
    result = public_result(out)
    result["output_format"] = fmt
    result["mode"] = mode
    result["message"] = f"已处理完成，输出 `workspace/downloads/{out.name}`"
    return result
