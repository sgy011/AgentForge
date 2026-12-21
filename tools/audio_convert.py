"""音频转码（本地 ffmpeg，无女娲）；支持 ZIP 内批量转换。"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import List, Optional

from config import DOWNLOAD_DIR, FFMPEG_PATH
from services.codec_fix import open_zip
from tools.file_utils import ensure_unique, public_result, resolve_local_path, safe_stem

ALLOWED = {"mp3", "wav", "flac", "aac", "ogg", "m4a", "wma"}
AUDIO_SUFFIXES = {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma"}


def _find_ffmpeg() -> str:
    p = Path(FFMPEG_PATH)
    if p.is_file():
        return str(p)
    which = shutil.which("ffmpeg")
    if which:
        return which
    raise RuntimeError("未找到 ffmpeg，请安装或在 .env 设置 FFMPEG_PATH")


def _parse_audio_fmt(output_format: str, requirement: str) -> str:
    import re

    fmt = (output_format or "mp3").strip().lower().lstrip(".")
    if requirement:
        t = requirement.lower()
        for cand in ALLOWED:
            if re.search(rf"(?:转成|转换为?|转码|to)\s*{cand}\b", t) or t.strip() == cand:
                fmt = cand
                break
    if fmt not in ALLOWED:
        raise ValueError(f"不支持的音频格式: {fmt}，可选: {sorted(ALLOWED)}")
    return fmt


def _ffmpeg_convert(src: Path, out: Path, fmt: str, bitrate: str, ffmpeg: str) -> None:
    cmd = [ffmpeg, "-y", "-i", str(src), "-vn"]
    if fmt == "mp3":
        cmd += ["-codec:a", "libmp3lame", "-b:a", bitrate or "192k"]
    elif fmt == "wav":
        cmd += ["-codec:a", "pcm_s16le"]
    elif fmt == "flac":
        cmd += ["-codec:a", "flac"]
    elif fmt in ("aac", "m4a"):
        cmd += ["-codec:a", "aac", "-b:a", bitrate or "192k"]
    elif fmt == "ogg":
        cmd += ["-codec:a", "libvorbis", "-b:a", bitrate or "192k"]
    else:
        cmd += ["-b:a", bitrate or "192k"]
    cmd.append(str(out))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0 or not out.is_file():
        raise RuntimeError(f"ffmpeg 失败: {(proc.stderr or proc.stdout or '')[-800:]}")


def convert_zip_audio(
    file_path: str,
    output_format: str = "mp3",
    bitrate: str = "192k",
    requirement: str = "",
    zip_name: str = "",
) -> dict:
    """
    ZIP 批量音频：不符目标格式的转码；已是目标格式的原样保留；
    非音频原样保留；全部打回一个新 ZIP。
    """
    fmt = _parse_audio_fmt(output_format, requirement)
    src = resolve_local_path(file_path)
    if src.suffix.lower() != ".zip":
        raise ValueError(f"不是 ZIP 文件: {src.name}")

    target_suf = {f".{fmt}"}
    if fmt == "m4a":
        target_suf.add(".aac")

    ffmpeg = _find_ffmpeg()
    converted = 0
    kept = 0
    skipped = 0
    errors: List[str] = []
    members: List[str] = []

    out_name = (zip_name or "").strip() or f"{safe_stem(src.name)}_to_{fmt}"
    out_name = safe_stem(out_name, fallback=f"batch_{fmt}")
    out_zip = ensure_unique(DOWNLOAD_DIR / f"{out_name}.zip")

    with tempfile.TemporaryDirectory(prefix="yz_aud_") as tmp:
        tmp_dir = Path(tmp)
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
                stem = safe_stem(base, fallback="audio")

                def _arc(new_base: str) -> str:
                    return new_base if parent in (".", "") else f"{parent}/{new_base}"

                if suffix not in AUDIO_SUFFIXES:
                    zout.writestr(name, data)
                    skipped += 1
                    continue

                if suffix in target_suf:
                    new_name = _arc(f"{stem}.{fmt}")
                    zout.writestr(new_name, data)
                    members.append(new_name)
                    kept += 1
                    continue

                try:
                    in_path = tmp_dir / f"in_{uuid.uuid4().hex[:8]}{suffix}"
                    out_path = tmp_dir / f"out_{uuid.uuid4().hex[:8]}.{fmt}"
                    in_path.write_bytes(data)
                    _ffmpeg_convert(in_path, out_path, fmt, bitrate or "192k", ffmpeg)
                    new_name = _arc(f"{stem}.{fmt}")
                    zout.writestr(new_name, out_path.read_bytes())
                    members.append(new_name)
                    converted += 1
                except Exception as e:
                    errors.append(f"{base}: {e}")
                    zout.writestr(name, data)
                    skipped += 1

    total = converted + kept
    if total == 0:
        if out_zip.exists():
            out_zip.unlink(missing_ok=True)
        raise ValueError(
            f"ZIP 内未找到音频。跳过 {skipped} 项。"
            + (f" 错误: {errors[:3]}" if errors else "")
        )

    result = public_result(out_zip)
    result.update(
        {
            "output_format": fmt,
            "converted": converted,
            "kept": kept,
            "skipped": skipped,
            "members": members[:80],
            "errors": errors[:10],
            "source_zip": str(src),
            "message": (
                f"ZIP 音频已处理：转换 {converted} 个 → {fmt}，保留已是 {fmt} 的 {kept} 个；"
                f"输出 workspace/downloads/{out_zip.name}"
            ),
        }
    )
    return result


def convert_audio(
    file_path: str,
    output_format: str = "mp3",
    bitrate: str = "192k",
    requirement: str = "",
) -> dict:
    """
    将本地音频转为目标格式（依赖 ffmpeg）。
    若 file_path 为 .zip：批量处理包内音频，返回新 ZIP。
    requirement 示例：「转成 mp3」「转 wav」。
    """
    src = resolve_local_path(file_path)
    if src.suffix.lower() == ".zip":
        default_fmt = "mp3"
        if requirement:
            default_fmt = _parse_audio_fmt(output_format or "mp3", requirement)
        elif output_format:
            default_fmt = _parse_audio_fmt(output_format, "")
        return convert_zip_audio(
            file_path=str(src),
            output_format=default_fmt,
            bitrate=bitrate,
            requirement=requirement,
        )

    fmt = _parse_audio_fmt(output_format, requirement)
    ffmpeg = _find_ffmpeg()
    out = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(src.name)}.{fmt}")
    if fmt == "m4a":
        out = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(src.name)}.m4a")
    _ffmpeg_convert(src, out, fmt, bitrate or "192k", ffmpeg)
    result = public_result(out)
    result["output_format"] = fmt
    return result
