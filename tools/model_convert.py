"""模型格式转换（.pt/.pth → ONNX 等），实现位于 vendor.model_converter。"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional

from config import DOWNLOAD_DIR, UPLOAD_DIR
from tools.file_utils import ensure_unique, public_result, resolve_local_path

# 避免 torch.hub / ultralytics 交互式「trust repo」把进程挂死
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("YOLO_VERBOSE", "False")
os.environ.setdefault("ULTRALYTICS_OFFLINE", "1")

_OUT_FMTS = ("onnx", "tflite", "pt", "pth", "pkl")
_IN_EXTS = (".pt", ".pth", ".pkl", ".onnx", ".h5", ".keras", ".pb", ".tflite", ".mar")




def _parse_output_format(output_format: str = "", requirement: str = "") -> str:
    blob = f"{output_format or ''} {requirement or ''}".lower()
    # 常见笔误：onn / onix → onnx
    blob = re.sub(r"\bonn(?:x|ix)?\b", "onnx", blob)
    blob = blob.replace("转换成onn", "转换成onnx").replace("转成onn", "转成onnx")
    for fmt in _OUT_FMTS:
        if re.search(rf"(?:转成|转换为?|to|export(?:ed)?\s+to)\s*{fmt}\b", blob) or re.search(
            rf"\b{fmt}\b", blob
        ):
            return fmt
    raw = (output_format or "").strip().lower().lstrip(".")
    if raw in ("onn", "onix"):
        raw = "onnx"
    if raw in _OUT_FMTS:
        return raw
    return "onnx"


def _find_model_in_workspace(hint: str = "") -> Optional[Path]:
    """按文件名提示或取 uploads 中最新模型文件。"""
    hint_name = ""
    m = re.search(
        r"([^\s\"'<>\\/]+\.(?:pt|pth|pkl|onnx|h5|keras|pb|tflite|mar))",
        hint or "",
        re.I,
    )
    if m:
        hint_name = m.group(1)

    cands: List[Path] = []
    for base in (UPLOAD_DIR, DOWNLOAD_DIR):
        if not base.is_dir():
            continue
        for p in base.iterdir():
            if p.is_file() and p.suffix.lower() in _IN_EXTS:
                cands.append(p)

    if not cands:
        return None
    if hint_name:
        low = hint_name.lower()
        for p in cands:
            if p.name.lower() == low:
                return p
        for p in cands:
            if low in p.name.lower() or p.stem.lower() in Path(hint_name).stem.lower():
                return p
    cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0]


def _meminfo_mb(*keys: str) -> Dict[str, Optional[int]]:
    out: Dict[str, Optional[int]] = {k: None for k in keys}
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                for k in keys:
                    if line.startswith(k + ":"):
                        out[k] = int(line.split()[1]) // 1024
    except Exception:
        pass
    return out


def _mem_available_mb() -> Optional[int]:
    return _meminfo_mb("MemAvailable").get("MemAvailable")


def _guard_low_memory(src: Path) -> None:
    """小内存机上 YOLO 导出易 OOM；有 Swap / 低内存导出时可放宽硬门槛。"""
    info = _meminfo_mb("MemAvailable", "SwapFree", "SwapTotal")
    avail = info.get("MemAvailable")
    if avail is None:
        return
    swap_free = int(info.get("SwapFree") or 0)
    size_mb = max(1, src.stat().st_size // (1024 * 1024))
    name = src.name.lower()
    looks_yolo = bool(re.search(r"yolo|ultralytics", name)) or size_mb >= 20
    # 低内存路径（关 onnxsim、单线程、子进程导出）峰值约 1.0–1.3GB；Swap 可再缓冲
    need = 1050 if looks_yolo else max(400, size_mb * 6)
    budget = avail + max(0, swap_free // 2)
    # 接近阈值时启用低内存导出，而不是直接拒绝
    if budget < need + 250:
        os.environ["MODEL_CONVERT_LOW_MEM"] = "1"
    if budget < need:
        raise RuntimeError(
            f"服务器可用内存约 {avail}MB（Swap 空闲 {swap_free}MB），"
            f"不足以将 `{src.name}`（约 {size_mb}MB）"
            f"导出为 ONNX/TFLite（低内存模式预估需要 ≥{need}MB）。"
            "请换更小权重、在更高内存机器上转换，或为机器增加内存/Swap。"
        )
    if avail < 1600:
        os.environ["MODEL_CONVERT_LOW_MEM"] = "1"


def convert_model(
    file_path: str = "",
    output_format: str = "onnx",
    requirement: str = "",
    input_shape: str = "",
    opset_version: int = 12,
) -> dict:
    """
    将本地模型转为目标格式（默认 onnx）。
    file_path 可空：自动使用 uploads 中与消息匹配或最新的模型文件。
    requirement 示例：「转成 onnx」「YOLOE-11s.pt 转换成 ONNX」。
    """
    fmt = _parse_output_format(output_format, requirement)
    src: Optional[Path] = None
    raw = (file_path or "").strip()
    if raw:
        try:
            src = resolve_local_path(raw)
        except Exception:
            src = None
    if src is None:
        src = _find_model_in_workspace(f"{raw} {requirement}")
    if src is None or not src.is_file():
        raise FileNotFoundError("请先上传模型文件（如 .pt / .pth）")

    _guard_low_memory(src)

    shape_list = None
    shape_raw = (input_shape or "").strip()
    if shape_raw:
        try:
            shape_list = [int(x) for x in re.split(r"[,x×\s]+", shape_raw) if x.strip()]
        except ValueError as e:
            raise ValueError("input_shape 应为逗号分隔整数，如 1,3,640,640") from e

    try:
        from vendor.model_converter import ModelConverter
    except Exception as e:
        raise RuntimeError(
            f"模型转换器不可用（需安装 torch/ultralytics/onnx 等依赖）: {e}"
        ) from e

    converter = ModelConverter(str(UPLOAD_DIR), str(DOWNLOAD_DIR))
    data, info = converter.convert_model(
        str(src),
        fmt,
        input_shape=shape_list,
        opset_version=int(opset_version or 12),
    )
    if not data:
        raise RuntimeError("转换结果为空")

    out_name = f"{src.stem}.{fmt}"
    out = ensure_unique(DOWNLOAD_DIR / out_name)
    out.write_bytes(data)
    result = public_result(out)
    result.update(
        {
            "ok": True,
            "source": str(src.resolve()),
            "source_name": src.name,
            "output_format": fmt,
            "model_info": info if isinstance(info, dict) else {"info": str(info)},
            "message": (
                f"已将 `{src.name}` 转换为 {fmt.upper()}；"
                f"输出 `workspace/downloads/{out.name}`"
            ),
        }
    )
    return result
