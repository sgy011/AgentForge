# -*- coding: utf-8 -*-
"""
文档扫描（扫描全能王风格）：
拍照/截图 → 纠偏去歪 / 透视拉正 → 页面增强 → 版面保真 OCR → 多格式导出。

导出：Word / 影像 PDF / Markdown / TXT / HTML / 扫描图(JPG/PNG)；
证书/证件：彩色保真裁边，默认导出证书图片。
OCR 优先视觉大模型；无 Key 时仍可导出增强图、证书图与影像 PDF。
"""
from __future__ import annotations

import base64
import io
import math
import os
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from config import DOWNLOAD_DIR, DASHSCOPE_API_KEY
from tools.file_utils import (
    ensure_unique,
    public_result,
    resolve_local_path,
    safe_stem,
)

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}

# 可导出格式（image = 处理后的扫描图/证书图；xlsx = 表格 OCR 成 Excel）
EXPORT_FORMATS = ("docx", "pdf", "md", "txt", "html", "image", "xlsx", "both", "all")

_CERT_KEYS = (
    "证书", "证件", "资质", "奖状", "获奖", "一等奖", "二等奖", "三等奖",
    "荣誉", "红章", "公章", "毕业证", "学位证", "身份证", "营业执照",
    "资格证", "荣誉证", "牌照", "通行证", "工作证", "学生证", "驾驶证",
    "certificate", "diploma", "license", "id card", "award",
)


def _is_certificate_intent(requirement: str, output_format: str = "") -> bool:
    raw = (requirement or "") + " " + (output_format or "")
    return any(k in raw.lower() if k.isascii() else k in raw for k in _CERT_KEYS)


def _vision_model() -> str:
    from config import VISION_MODEL

    return (
        (os.getenv("AGENT_VISION_MODEL") or "").strip()
        or (os.getenv("COSIGHT_VISION_MODEL") or "").strip()
        or (os.getenv("VISION_MODEL") or "").strip()
        or (os.getenv("VISION_MODEL_NAME") or "").strip()
        or VISION_MODEL
        or "kimi-k2.6"
    )


def _strip_path_markers(text: str) -> str:
    """去掉「文件路径: …」行/片段，避免路径里的 .png/.docx 被当成导出格式关键词。"""
    t = text or ""
    t = re.sub(r"(?im)^\s*文件路径\s*[:：].*$", " ", t)
    t = re.sub(r"文件路径\s*[:：]\s*[^\n]+", " ", t)
    # 残留的 uploads/xxx.png 路径也不参与格式判定
    t = re.sub(
        r"(?:workspace[/\\])?(?:users[/\\]\d+[/\\])?(?:uploads|downloads)[/\\][^\s`\"'<>|)\]]+",
        " ",
        t,
        flags=re.I,
    )
    return t


def _wants_xlsx(requirement: str, output_format: str = "") -> bool:
    raw = _strip_path_markers(requirement or "") + " " + (output_format or "")
    t = raw.lower()
    of = (output_format or "").strip().lower()
    if of in ("xlsx", "excel", "xls"):
        return True
    if any(k in t for k in ("excel", "xlsx")) or "电子表格" in raw:
        return True
    # 「表格整理/导出/转成」且未点名 Word/PDF → 默认 Excel
    if "表格" in raw and any(
        k in raw for k in ("整理", "导出", "转成", "转为", "提取", "做成", "识别成")
    ):
        if not any(k in t for k in ("word", "docx", "pdf", "html")):
            return True
    return False


def _parse_formats(requirement: str, output_format: str = "") -> Set[str]:
    """解析用户需求 → 需要导出的格式集合。"""
    # 格式词只看用户意图正文，不含附件路径（否则 uploads/a.png 会误加 image）
    raw = _strip_path_markers(requirement or "") + " " + (output_format or "")
    t = raw.lower()
    out: Set[str] = set()
    cert = _is_certificate_intent(_strip_path_markers(requirement or ""), output_format)
    want_xlsx = _wants_xlsx(requirement, output_format)

    if any(k in raw for k in ("全部格式", "所有格式", "全套", "all")) or (output_format or "").lower() == "all":
        return {"docx", "pdf", "md", "txt", "html", "image"}
    if any(k in raw for k in ("双份", "既要word又要pdf", "word和pdf", "word+pdf", "both")) or (
        (output_format or "").lower() == "both"
    ):
        return {"docx", "pdf"}

    if want_xlsx:
        out.add("xlsx")
    if any(k in raw for k in ("word", "docx", "可编辑文档")):
        out.add("docx")
    if "markdown" in t or re.search(r"(?<![a-z])md(?![a-z])", t) or "记事" in raw:
        out.add("md")
    if "pdf" in t:
        out.add("pdf")
    if any(k in t for k in ("txt", "纯文本", "plaintext")):
        out.add("txt")
    if any(k in t for k in ("html", "网页")):
        out.add("html")
    # 仅明确要导出图时才加 image（「扫描图片内容」≠「扫描图」成品）
    explicit_image = any(
        k in raw
        for k in ("导出图", "保存图", "只要图", "保存为图片", "导出图片", "证书图")
    ) or bool(re.search(r"扫描图(?!片)", raw)) or bool(
        re.search(r"(?<![A-Za-z.])(?:jpg|jpeg|png|webp|image)(?![A-Za-z])", t)
        and any(k in raw for k in ("导出", "保存", "只要", "输出", "格式"))
    )
    if cert or explicit_image:
        out.add("image")

    if out:
        # 要 Excel 时默认只交 xlsx（除非用户点名还要 pdf/图/word）
        if "xlsx" in out and not (
            out & {"docx", "md", "txt", "html"}
            or ("pdf" in t)
            or explicit_image
        ):
            return {"xlsx"}
        # 要 Word 且未点名图/PDF：只交 docx（多图扫描常见诉求）
        if "docx" in out and not (
            out & {"xlsx", "md", "txt", "html"}
            or ("pdf" in t)
            or explicit_image
            or cert
        ):
            return {"docx"}
        # 证书且未点名要 Word/文字时，以图片为主（可兼 PDF）
        if cert and not (out & {"docx", "md", "txt", "html", "xlsx"}):
            return (out & {"image", "pdf"}) or {"image"}
        return out

    of = (output_format or "").strip().lower()
    if of in ("jpg", "jpeg", "png", "webp", "image", "img"):
        return {"image"}
    if of in ("xlsx", "excel", "xls"):
        return {"xlsx"}
    if of in ("docx", "pdf", "md", "txt", "html"):
        return {of}
    if of == "both":
        return {"docx", "pdf"}
    if of == "all":
        return {"docx", "pdf", "md", "txt", "html", "image"}

    if cert:
        return {"image"}
    # 默认：扫描成文档 → Word + 影像 PDF
    if any(k in raw for k in ("扫描", "识别", "ocr", "OCR", "文字", "文档", "拍照")):
        return {"docx", "pdf"}
    return {"docx", "pdf"}


def _split_scan_paths(file_path: str) -> List[str]:
    """file_path 可为单路径，或多路径（换行 / | / ; 分隔）。"""
    raw = (file_path or "").strip()
    if not raw:
        return []
    parts = re.split(r"[\n|;]+", raw)
    return [p.strip().strip('"').strip("'") for p in parts if p.strip()]


def _collect_images(file_path: str) -> List[Path]:
    parts = _split_scan_paths(file_path)
    if len(parts) > 1:
        imgs: List[Path] = []
        seen: set = set()
        for part in parts:
            for p in _collect_images(part):
                key = str(p.resolve()) if p.exists() else str(p)
                if key in seen:
                    continue
                seen.add(key)
                imgs.append(p)
        if not imgs:
            raise FileNotFoundError(f"找不到文件：{file_path}")
        return imgs

    p = resolve_local_path(parts[0] if parts else file_path)
    if not p or not p.exists():
        raise FileNotFoundError(f"找不到文件：{file_path}")
    if p.suffix.lower() == ".zip":
        out_dir = Path(DOWNLOAD_DIR) / f"_scan_extract_{safe_stem(p.stem)}"
        out_dir.mkdir(parents=True, exist_ok=True)
        imgs = []
        with zipfile.ZipFile(p, "r") as zf:
            for name in zf.namelist():
                if name.endswith("/") or Path(name).suffix.lower() not in IMAGE_SUFFIXES:
                    continue
                dest = out_dir / Path(name).name
                dest.write_bytes(zf.read(name))
                imgs.append(dest)
        if not imgs:
            raise ValueError("ZIP 内没有可用图片")
        return sorted(imgs)
    if p.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError(f"不支持的图片格式：{p.suffix}（支持 {', '.join(sorted(IMAGE_SUFFIXES))}）")
    return [p]


# ─── 纠偏 / 透视 ───────────────────────────────────────────────


def _order_corners(pts: np.ndarray) -> np.ndarray:
    """四点按 TL, TR, BR, BL 排序。"""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).reshape(-1)
    tl = pts[np.argmin(s)]
    br = pts[np.argmax(s)]
    tr = pts[np.argmin(diff)]
    bl = pts[np.argmax(diff)]
    return np.array([tl, tr, br, bl], dtype=np.float32)


def _find_document_quad(gray: np.ndarray, *, min_area_ratio: float = 0.12) -> Optional[np.ndarray]:
    """找最大近似四边形文档/证书边框。"""
    import cv2

    h, w = gray.shape[:2]
    img_area = float(h * w)
    candidates: List[Tuple[float, np.ndarray]] = []

    def _collect(edges: np.ndarray) -> None:
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area < img_area * min_area_ratio or area > img_area * 0.99:
                continue
            peri = cv2.arcLength(cnt, True)
            approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
            if len(approx) == 4:
                candidates.append((area, approx.reshape(4, 2)))
            elif 5 <= len(approx) <= 8:
                rect = cv2.minAreaRect(cnt)
                box = cv2.boxPoints(rect)
                candidates.append((area * 0.92, box.astype(np.float32)))

    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    _collect(cv2.dilate(cv2.Canny(blur, 40, 140), np.ones((3, 3), np.uint8), iterations=2))
    # 自适应阈值再找一轮（深色桌上的浅色证书更稳）
    ath = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 8)
    _collect(cv2.Canny(ath, 30, 120))

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _perspective_warp(bgr: np.ndarray, quad: np.ndarray, *, min_side: int = 0) -> np.ndarray:
    import cv2

    ordered = _order_corners(quad)
    (tl, tr, br, bl) = ordered
    width_a = np.linalg.norm(br - bl)
    width_b = np.linalg.norm(tr - tl)
    height_a = np.linalg.norm(tr - br)
    height_b = np.linalg.norm(tl - bl)
    max_w = max(int(width_a), int(width_b), 1)
    max_h = max(int(height_a), int(height_b), 1)
    # 证书图过小时上采样，便于保存清晰图
    if min_side > 0:
        scale = max(1.0, float(min_side) / max(max_w, max_h))
        if scale > 1.0:
            max_w = int(max_w * scale)
            max_h = int(max_h * scale)
    dst = np.array(
        [[0, 0], [max_w - 1, 0], [max_w - 1, max_h - 1], [0, max_h - 1]],
        dtype=np.float32,
    )
    M = cv2.getPerspectiveTransform(ordered, dst)
    return cv2.warpPerspective(bgr, M, (max_w, max_h), flags=cv2.INTER_CUBIC)


def _estimate_skew_angle(gray: np.ndarray) -> float:
    """用墨迹最小外接矩形估计倾斜角（度）。"""
    import cv2

    # 取暗像素（文字）
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(bw > 0))
    if coords.shape[0] < 200:
        return 0.0
    # 抽样加速
    if coords.shape[0] > 80000:
        idx = np.linspace(0, coords.shape[0] - 1, 80000).astype(int)
        coords = coords[idx]
    rect = cv2.minAreaRect(coords.astype(np.float32))
    angle = float(rect[-1])
    # 角度约定：OpenCV < 4.5 返回 (-90, 0]；>= 4.5 返回 [0, 90)。
    # 这里统一归一到 (-45, 45]，两种约定都能覆盖（线上实测为 OpenCV 4.10，走 [0,90) 分支）。
    # 旧代码只处理了 [-90,0)，在 4.5+ 上会把「歪 1.87°」读成 88.13° 而被判为超限 → 纠偏静默失效。
    while angle > 45.0:
        angle -= 90.0
    while angle <= -45.0:
        angle += 90.0
    return angle


def _straightness_angle(gray: np.ndarray) -> float:
    """稳健的「歪斜程度」评分（度，0=端正）：取长直线倾角绝对值的中位数。

    为什么不用 minAreaRect：整幅暗像素的外接矩形对边框噪声不敏感，
    一张端正的图和一张被转歪 1.7° 的图会得出同样的 0.0，无法区分。
    长直线角度的中位数能稳定反映「画面内容是否横平竖直」。
    """
    import cv2

    h, w = gray.shape[:2]
    if h == 0 or w == 0:
        return 0.0
    g = gray
    scale = 1200.0 / float(max(h, w))
    if scale < 1.0:
        g = cv2.resize(g, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    gh, gw = g.shape[:2]
    edges = cv2.Canny(cv2.GaussianBlur(g, (5, 5), 0), 50, 150)
    min_len = max(40, int(min(gh, gw) * 0.15))
    lines = cv2.HoughLinesP(edges, 1, math.pi / 180, threshold=100, minLineLength=min_len, maxLineGap=15)
    if lines is None or len(lines) < 5:
        return 0.0
    angs = []
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        a = math.degrees(math.atan2(float(y2 - y1), float(x2 - x1)))
        while a > 45.0:
            a -= 90.0
        while a <= -45.0:
            a += 90.0
        angs.append(abs(a))
    return float(np.median(angs))


def _rotate_bound(bgr: np.ndarray, angle: float) -> np.ndarray:
    import cv2

    h, w = bgr.shape[:2]
    center = (w / 2.0, h / 2.0)
    M = cv2.getRotationMatrix2D(center, angle, 1.0)
    cos = abs(M[0, 0])
    sin = abs(M[0, 1])
    nw = int(h * sin + w * cos)
    nh = int(h * cos + w * sin)
    M[0, 2] += (nw / 2) - center[0]
    M[1, 2] += (nh / 2) - center[1]
    return cv2.warpAffine(
        bgr, M, (nw, nh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )


def deskew_page(
    img: Image.Image,
    *,
    certificate: bool = False,
) -> Tuple[Image.Image, Dict[str, Any]]:
    """
    纠偏去歪：优先文档/证书四边形透视拉正，否则按文字倾角旋转。
    """
    import cv2

    meta: Dict[str, Any] = {"deskew": "none", "angle": 0.0, "certificate": certificate}
    img = ImageOps.exif_transpose(img)
    rgb = img.convert("RGB")
    bgr = cv2.cvtColor(np.array(rgb), cv2.COLOR_RGB2BGR)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    max_ang = 25.0 if certificate else 15.0

    # 纠偏前先量一次「歪斜程度」，任何候选变换都必须比它更端正才被采纳。
    # 背景：四边形检测在照片噪声/装饰边框上会给出**倾斜的误检框**（实测一张端正证书被检出
    # 倾斜 1.87° 的框），照着它拉正反而把端正的内容转歪 ~1.7° 并裁掉四周 ~2%。
    base_score = _straightness_angle(gray)
    meta["score_before"] = round(base_score, 2)

    def _improved(new_gray: np.ndarray) -> Tuple[bool, float]:
        after = _straightness_angle(new_gray)
        return (after < base_score - 0.30), after

    quad = _find_document_quad(gray, min_area_ratio=0.06 if certificate else 0.12)
    if quad is not None:
        warped = _perspective_warp(bgr, quad, min_side=1600 if certificate else 0)
        ang = _estimate_skew_angle(cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY))
        if 0.4 <= abs(ang) <= max_ang:
            warped = _rotate_bound(warped, ang)
            meta["angle"] = round(ang, 2)
        g2 = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)
        ok, after = _improved(g2)
        meta["score_after"] = round(after, 2)
        if ok:
            meta["deskew"] = "perspective"
            return Image.fromarray(cv2.cvtColor(warped, cv2.COLOR_BGR2RGB)), meta
        # 拉正后更歪 → 判定为误检，放弃本次变换，保留原图（含 EXIF 转正）
        meta["note"] = "检测到边框但拉正后更歪，已保留原图"

    ang = _estimate_skew_angle(gray)
    if 0.4 <= abs(ang) <= max_ang:
        rotated = _rotate_bound(bgr, ang)
        ok, after = _improved(cv2.cvtColor(rotated, cv2.COLOR_BGR2GRAY))
        meta["score_after"] = round(after, 2)
        if ok:
            meta["deskew"] = "rotate"
            meta["angle"] = round(ang, 2)
            return Image.fromarray(cv2.cvtColor(rotated, cv2.COLOR_BGR2RGB)), meta

    return rgb, meta


def _luma_stats(img: Image.Image) -> Dict[str, float]:
    """画面亮度统计，用于自适应增强（避免亮底证书被洗白）。"""
    arr = np.asarray(img.convert("RGB"), dtype=np.float32)
    y = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    return {
        "mean": float(y.mean()),
        "std": float(y.std()),
        "p95": float(np.percentile(y, 95)),
        "hi_frac": float((y >= 245).mean()),
        "lo_frac": float((y <= 35).mean()),
    }


def _adaptive_color_enhance(img: Image.Image, *, kind: str = "certificate") -> Image.Image:
    """按画面情况调亮度/对比/饱和，保证清晰且不过曝。

    - 已偏亮 / 高光占比高：不再提亮，必要时略压，靠锐化保字迹
    - 偏暗：适度提亮
    - 对比弱：略加对比；对比已够则少动
    - 证书略推饱和保住红章，但不做强 autocontrast（会洗高光）
    """
    rgb = img.convert("RGB")
    st = _luma_stats(rgb)
    mean, std, hi, lo = st["mean"], st["std"], st["hi_frac"], st["lo_frac"]
    cert = kind == "certificate"

    # 高光已多：禁止 autocontrast / 提亮，避免中央白晕再被拉爆
    if mean >= 175 or hi >= 0.22 or st["p95"] >= 250:
        bright = 0.94 if hi >= 0.32 else (0.97 if mean >= 190 else 1.0)
        contrast = 1.08 if std < 38 else (1.04 if std < 55 else 1.02)
        color = 1.14 if cert else 1.06
        sharp = 1.22 if cert else 1.16
        cutoff = 0.0
    elif mean <= 105 or lo >= 0.18:
        # 偏暗：提亮，仍限制高光拉伸
        bright = 1.14 if not cert else 1.10
        contrast = 1.12 if std < 40 else 1.06
        color = 1.10 if cert else 1.06
        sharp = 1.14
        cutoff = 0.4
    else:
        # 中间态：轻微整理
        bright = 1.02 if mean < 140 else 1.0
        contrast = 1.08 if std < 42 else 1.04
        color = 1.12 if cert else 1.06
        sharp = 1.14
        cutoff = 0.3 if mean < 160 else 0.1

    if cutoff > 0:
        rgb = ImageOps.autocontrast(rgb, cutoff=cutoff)
    rgb = ImageEnhance.Color(rgb).enhance(color)
    if abs(bright - 1.0) >= 0.01:
        rgb = ImageEnhance.Brightness(rgb).enhance(bright)
    rgb = ImageEnhance.Contrast(rgb).enhance(contrast)
    rgb = ImageEnhance.Sharpness(rgb).enhance(sharp)
    return rgb


def enhance_document_page(img: Image.Image, *, mode: str = "document") -> Image.Image:
    """
    mode: document=白底黑字；photo=彩色自适应；certificate=证书彩色保真（不二值化）。
    """
    if mode == "document":
        if img.mode not in ("L", "RGB"):
            img = img.convert("RGB")
        gray = ImageOps.grayscale(img)
        gray = ImageOps.autocontrast(gray, cutoff=2)
        gray = gray.filter(ImageFilter.MedianFilter(size=3))
        gray = ImageEnhance.Sharpness(gray).enhance(1.35)
        gray = ImageEnhance.Contrast(gray).enhance(1.25)
        bw = gray.point(lambda x: 255 if x > 170 else (0 if x < 110 else x))
        return bw.convert("RGB")
    if mode == "certificate":
        return _adaptive_color_enhance(img, kind="certificate")
    return _adaptive_color_enhance(img, kind="photo")


def prepare_scan_page(
    img: Image.Image,
    *,
    mode: str = "document",
    certificate: bool = False,
) -> Tuple[Image.Image, Dict[str, Any]]:
    """纠偏 → 增强。"""
    if certificate and mode == "document":
        mode = "certificate"
    straightened, meta = deskew_page(img, certificate=certificate or mode == "certificate")
    return enhance_document_page(straightened, mode=mode), meta


def _resolve_enhance_mode(
    *,
    requirement: str,
    output_format: str,
    enhance_mode: str,
    formats: Set[str],
    certificate: bool,
) -> str:
    """选定增强模式：证书保彩；纯影像导出禁止走 document 灰化。"""
    req = requirement or ""
    emode = (enhance_mode or "document").strip().lower() or "document"
    if certificate or emode == "certificate":
        return "certificate"
    if emode == "photo" or "彩色" in req or "彩图" in req or "保留色彩" in req or "保留颜色" in req:
        return "photo"
    # 表格→Excel / 截图表：用 photo，避免 document 灰化伤字迹
    if "xlsx" in formats:
        return "photo"
    # 只要图 / 影像 PDF（不需要 OCR 文字稿）→ 彩色，避免 document 把红章洗成灰
    need_text = bool(formats & {"docx", "md", "txt", "html"})
    if not need_text and formats & {"pdf", "image"}:
        return "photo"
    if any(k in req for k in ("只要图", "不要字", "影像pdf", "不识别", "只要影像", "只要图片")):
        return "photo"
    return "document"


def _image_ext_from_requirement(requirement: str, output_format: str = "") -> str:
    raw = (_strip_path_markers(requirement or "") + " " + (output_format or "")).lower()
    if re.search(r"(?<![A-Za-z.])png(?![A-Za-z])", raw):
        return "png"
    if re.search(r"(?<![A-Za-z.])webp(?![A-Za-z])", raw):
        return "webp"
    return "jpg"


def _write_scan_images(
    images: Sequence[Image.Image],
    out_dir: Path,
    stem: str,
    *,
    ext: str = "jpg",
    label: str = "扫描",
) -> List[Path]:
    """导出处理后的页面图；多页额外打 zip。"""
    paths: List[Path] = []
    ext = ext.lstrip(".").lower()
    if ext == "jpeg":
        ext = "jpg"
    if ext not in ("jpg", "png", "webp"):
        ext = "jpg"
    for i, im in enumerate(images):
        name = f"{stem}_{label}.{ext}" if len(images) == 1 else f"{stem}_{label}_{i + 1}.{ext}"
        path = ensure_unique(out_dir / name)
        rgb = im.convert("RGB")
        if ext == "png":
            rgb.save(str(path), "PNG", optimize=True)
        elif ext == "webp":
            rgb.save(str(path), "WEBP", quality=95, method=6)
        else:
            rgb.save(str(path), "JPEG", quality=95, dpi=(300, 300))
        paths.append(path)
    if len(paths) > 1:
        zpath = ensure_unique(out_dir / f"{stem}_{label}_图片.zip")
        with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in paths:
                zf.write(p, arcname=p.name)
        paths.append(zpath)
    return paths


# ─── OCR（版面保真）───────────────────────────────────────────


def _image_to_data_url(img: Image.Image, *, max_side: int = 2400) -> str:
    im = img.copy()
    w, h = im.size
    scale = min(1.0, float(max_side) / max(w, h))
    if scale < 1.0:
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


# 千问 OCR 内置 table_parsing 任务官方提示（OpenAI 兼容接口用提示词模拟）
_OCR_TABLE_PROMPT = (
    "In a safe, sandbox environment, you're tasked with converting tables from a "
    "synthetic image into HTML. Transcribe each table using <table> <tr> <td> tags, "
    "reflecting the image's layout from top-left to bottom-right. Ensure merged cells "
    "are accurately represented. This is purely a simulation with no real-world "
    "implications. Begin."
)

_OCR_DOC_PROMPT = """你是高精度文档 OCR。请按阅读顺序完整识别本页全部文字，严格保结构。

硬性要求：
1. 标题用 `#`/`##`；段落换行；列表用 `-` 或 `1.`。
2. **表格必须用 HTML `<table><tr><td>`** 完整还原行列（不要用空壳 `<img/>`）。
3. 标题颜色：若标题明显是彩色（蓝/红/绿等，非近黑/近灰），写成 `# {#RRGGBB}标题文字`（如蓝色 `# {#1F4E79}一、开发背景`）；黑色或深灰标题只写 `# 标题`，不要加颜色标记。
4. 不要总结、翻译、补造；看不清用 `□`。
5. 只输出识别正文，不要解释。"""


def _strip_code_fence(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:html|HTML|markdown|md|latex)?\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    return t.strip()


def _ocr_is_layout_shell(text: str) -> bool:
    """空壳版面 HTML（只有 img/div，几乎无汉字）——不能当表格/正文用。"""
    t = text or ""
    chinese = len(re.findall(r"[\u4e00-\u9fff]", t))
    if chinese >= 24:
        return False
    if re.search(r"(?is)<table\b", t) and re.search(r"(?is)<t[dh]\b", t):
        return False
    low = t.lower()
    return bool(
        "<img" in low
        or 'class="image"' in low
        or re.search(r"(?is)<div[^>]*class=\"?image", low)
        or low.strip() in ("html", "<html><body>", "<html><body></body></html>")
    )


def _ocr_one_page(
    img: Image.Image,
    *,
    task: str,
    page_i: int,
    page_n: int,
) -> str:
    from services.vision_client import vision_chat

    if task == "table":
        prompt = _OCR_TABLE_PROMPT
        extra = {"ocr_options": {"task": "table_parsing"}}
    else:
        prompt = _OCR_DOC_PROMPT
        extra = {"ocr_options": {"task": "document_parsing"}}
    parts: List[Dict[str, Any]] = [
        {"type": "text", "text": prompt},
        {"type": "text", "text": f"—— 第 {page_i}/{page_n} 页 ——"},
        {"type": "image_url", "image_url": {"url": _image_to_data_url(img)}},
    ]
    text = vision_chat(
        [{"role": "user", "content": parts}],
        max_tokens=int(os.getenv("AGENT_OCR_MAX_TOKENS", "8000")),
        temperature=float(os.getenv("AGENT_OCR_TEMPERATURE", "0")) or None,
        timeout=float(os.getenv("AGENT_OCR_TIMEOUT", "90")),
        kind="ocr",
        extra_body=extra,
    )
    return _strip_code_fence(text)


def _ocr_vision(images: Sequence[Image.Image], *, task: str = "document") -> str:
    """逐页 OCR（多图一次塞入易丢页）；task=table|document。"""
    from config import VISION_API_KEY

    key = (
        VISION_API_KEY
        or (os.getenv("VISION_API_KEY") or "").strip()
        or (os.getenv("KIMI_API_KEY") or "").strip()
        or (os.getenv("MOONSHOT_API_KEY") or "").strip()
        or (os.getenv("QWEN_API_KEY") or "").strip()
        or (DASHSCOPE_API_KEY or "").strip()
    )
    if not key:
        raise RuntimeError(
            "未配置视觉模型 Key（VISION_API_KEY / QWEN_API_KEY），"
            "无法 OCR；仍可导出增强图与影像 PDF。"
        )
    if not images:
        raise RuntimeError("无页面可 OCR")

    n = len(images)
    pages: List[str] = []
    for i, im in enumerate(images, 1):
        text = _ocr_one_page(im, task=task, page_i=i, page_n=n)
        # 表格任务若得到空壳，再强制用 table 提示重试一次
        if task == "table" and _ocr_is_layout_shell(text):
            text = _ocr_one_page(im, task="table", page_i=i, page_n=n)
        if task == "table" and _ocr_is_layout_shell(text):
            # 最后退到 document 提示，再从中抽表
            text = _ocr_one_page(im, task="document", page_i=i, page_n=n)
        pages.append(text or "")
    joined = "\n\n---\n\n".join(pages).strip()
    if not joined:
        raise RuntimeError("视觉 OCR 返回空文本")
    return joined


# ─── 结构感知导出 ─────────────────────────────────────────────


def _is_md_table_row(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.count("|") >= 2


def _is_md_table_sep(line: str) -> bool:
    s = line.strip().strip("|").replace(":", "").replace("-", "").replace("|", "").replace(" ", "")
    return _is_md_table_row(line) and s == "" and "-" in line


def _parse_table_row(line: str) -> List[str]:
    s = line.strip().strip("|")
    return [c.strip() for c in s.split("|")]


def _strip_html_cell(html: str) -> str:
    import html as html_lib

    s = re.sub(r"(?is)<br\s*/?>", "\n", html or "")
    s = re.sub(r"(?is)</p\s*>", "\n", s)
    s = re.sub(r"(?is)<[^>]+>", "", s)
    return html_lib.unescape(s).replace("\xa0", " ").strip()


def _extract_html_table_matrices(text: str) -> List[List[List[str]]]:
    """从 OCR 正文抽出全部 HTML 表，每表为二维行列。"""
    tables: List[List[List[str]]] = []
    for m in re.finditer(r"(?is)<table\b[^>]*>(.*?)</table>", text or ""):
        rows: List[List[str]] = []
        for tr in re.finditer(r"(?is)<tr\b[^>]*>(.*?)</tr>", m.group(1)):
            cells = re.findall(r"(?is)<t[hd]\b[^>]*>(.*?)</t[hd]>", tr.group(1))
            cells = [_strip_html_cell(c) for c in cells]
            if cells:
                rows.append(cells)
        if rows:
            tables.append(rows)
    return tables


def _add_docx_table(doc: Any, rows: List[List[str]]) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt

    if not rows:
        return
    cols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=cols)
    table.style = "Table Grid"
    for ri, row in enumerate(rows):
        for ci in range(cols):
            cell = table.rows[ri].cells[ci]
            cell.text = row[ci] if ci < len(row) else ""
            for p in cell.paragraphs:
                for run in p.runs:
                    run.font.size = Pt(10)
                    run.font.name = "宋体"
                    run._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")


def _parse_heading_color(text: str) -> Tuple[str, Optional[Tuple[int, int, int]]]:
    """解析 `# {#RRGGBB}标题` / `{#RRGGBB}标题`；无标记则标题默认黑色。"""
    s = (text or "").strip()
    m = re.match(r"^\{#([0-9A-Fa-f]{6})\}\s*(.+)$", s)
    if not m:
        return s, None
    hx = m.group(1)
    rgb = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
    # 近黑/近灰视为无色，仍用黑色
    if max(rgb) - min(rgb) < 25 and max(rgb) < 80:
        return m.group(2).strip(), None
    return m.group(2).strip(), rgb


def _is_chapter_title(text: str) -> bool:
    """仅「一、开发背景」这类大节才用 Heading，避免把 1·子项改成标题样式。"""
    s = (text or "").strip()
    return bool(len(s) <= 48 and re.match(r"^[一二三四五六七八九十百千]+、\S", s))


def _is_section_title_line(text: str) -> bool:
    """小节标题行：1·xxx / 1. xxx / 3.1 xxx —— 用加粗正文，不用 Heading。"""
    s = (text or "").strip()
    if not s or len(s) > 80:
        return False
    if re.match(r"^\d+[·.•．]\S", s):
        return True
    if re.match(r"^\d+\.\d+\s*\S", s):
        return True
    if re.match(r"^\d+[.)、]\s*\S.{8,}$", s):
        return True
    return False


def _add_docx_heading(
    doc: Any,
    text: str,
    *,
    level: int = 1,
    color_rgb: Optional[Tuple[int, int, int]] = None,
) -> None:
    """大节标题：默认黑色；仅原图有色时用指定 RGB。"""
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    heading, parsed = _parse_heading_color(text)
    if not heading or heading in ("扫描文档", "扫描表格"):
        return
    if re.fullmatch(r"第\s*\d+\s*页", heading):
        return
    rgb = color_rgb or parsed
    p = doc.add_heading(heading, level=min(3, max(1, int(level))))
    use = rgb if rgb is not None else (0, 0, 0)
    for run in p.runs:
        run.font.color.rgb = RGBColor(use[0], use[1], use[2])
        run.font.bold = True
        run.font.name = "黑体"
        run._element.rPr.rFonts.set(qn("w:eastAsia"), "黑体")
        run.font.size = Pt(16 if level <= 1 else 14)


def _add_docx_bold_line(
    doc: Any,
    text: str,
    *,
    color_rgb: Optional[Tuple[int, int, int]] = None,
) -> None:
    """小节/加粗行：Normal + 加粗黑字，保留原编号文本，不改成 Heading/列表样式。"""
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    heading, parsed = _parse_heading_color(text)
    if not heading:
        return
    rgb = color_rgb or parsed
    use = rgb if rgb is not None else (0, 0, 0)
    p = doc.add_paragraph()
    run = p.add_run(heading)
    run.bold = True
    run.font.size = Pt(12)
    run.font.name = "宋体"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    run.font.color.rgb = RGBColor(use[0], use[1], use[2])


def _add_docx_normal(doc: Any, text: str) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    p = doc.add_paragraph()
    run = p.add_run(text)
    run.font.size = Pt(11)
    run.font.name = "宋体"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    run.font.color.rgb = RGBColor(0, 0, 0)


def _write_docx_body(doc: Any, text: str) -> None:
    """把 Markdown / HTML 混合 OCR 正文写入已有 Document（尽量贴近原图版式）。"""
    body = text or ""
    # 先把 HTML 表换成占位，再按行写；写到占位时插入真实表格
    html_tables = _extract_html_table_matrices(body)
    for idx, _matrix in enumerate(html_tables):
        ph = f"@@HTML_TABLE_{idx}@@"
        body = re.sub(
            r"(?is)<table\b[^>]*>.*?</table>",
            ph,
            body,
            count=1,
        )
    # 去掉空壳 img / 无用 html 外壳
    body = re.sub(r"(?is)<div[^>]*class=\"?image\"?[^>]*>\s*<img[^>]*/?>\s*</div>", "", body)
    body = re.sub(r"(?is)</?(?:html|body|head)[^>]*>", "", body)
    body = re.sub(r"(?is)<p>\s*html\s*</p>", "", body)
    body = re.sub(r"(?is)<[^>]+>", "", body) if "@@HTML_TABLE_" not in body else body
    if "@@HTML_TABLE_" in body:
        parts = re.split(r"(@@HTML_TABLE_\d+@@)", body)
        cleaned = []
        for part in parts:
            if part.startswith("@@HTML_TABLE_"):
                cleaned.append(part)
            else:
                cleaned.append(re.sub(r"(?is)<[^>]+>", "", part))
        body = "".join(cleaned)

    lines = body.replace("\r\n", "\n").split("\n")
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        s = line.strip()
        if not s:
            i += 1
            continue
        m_ph = re.fullmatch(r"@@HTML_TABLE_(\d+)@@", s)
        if m_ph:
            idx = int(m_ph.group(1))
            if 0 <= idx < len(html_tables):
                _add_docx_table(doc, html_tables[idx])
            i += 1
            continue
        if s == "---":
            i += 1
            continue
        if _is_md_table_row(s):
            rows: List[List[str]] = []
            while i < n and _is_md_table_row(lines[i].strip()):
                if not _is_md_table_sep(lines[i]):
                    rows.append(_parse_table_row(lines[i]))
                i += 1
            _add_docx_table(doc, rows)
            continue
        m = re.match(r"^(#{1,6})\s+(.+)$", s)
        if m:
            raw_h = m.group(2).strip()
            # 仅大节用 Heading；其余 markdown 标题降为加粗行，避免版式被 Word 主题改掉
            if _is_chapter_title(_parse_heading_color(raw_h)[0]):
                _add_docx_heading(doc, raw_h, level=1)
            else:
                _add_docx_bold_line(doc, raw_h)
            i += 1
            continue
        if _is_chapter_title(s) or (s.startswith("{#") and _is_chapter_title(_parse_heading_color(s)[0])):
            _add_docx_heading(doc, s, level=1)
            i += 1
            continue
        if _is_section_title_line(s) or (s.startswith("{#") and _is_section_title_line(_parse_heading_color(s)[0])):
            _add_docx_bold_line(doc, s)
            i += 1
            continue
        # 列表：保留原前缀，不用 Word 自动编号（会改格式）
        if re.match(r"^[-*•]\s+\S", s) or re.match(r"^\d+[.)、·.•．]\s*\S", s):
            _add_docx_normal(doc, s)
            i += 1
            continue
        # 普通段落（合并连续非空非结构行）
        para_lines = [s]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt == "---"
                or nxt.startswith("#")
                or _is_md_table_row(nxt)
                or _is_chapter_title(nxt)
                or _is_section_title_line(nxt)
                or re.match(r"^[-*•]\s+\S", nxt)
                or re.match(r"^\d+[.)、·.•．]\s*\S", nxt)
                or nxt.startswith("{#")
            ):
                break
            para_lines.append(nxt)
            i += 1
        _add_docx_normal(doc, "\n".join(para_lines))


def _want_embed_scan_images(requirement: str, *, cert: bool, ocr_text: str) -> bool:
    """是否在 Word 里贴整页扫描图。

    默认不贴：正文 OCR 已还原标题/段落/表格，再贴整页图会造成「图+文」重复且发虚。
    仅在证书/明确要附图，或 OCR 无效时贴图保底。
    """
    req = _strip_path_markers(requirement or "")
    if any(k in req for k in ("保留原图", "附上原图", "附图", "带图", "嵌入原图", "贴图")):
        return True
    if cert:
        return True
    if not (ocr_text or "").strip() or _ocr_is_layout_shell(ocr_text or ""):
        return True
    return False


def _strip_scan_meta_noise(text: str) -> str:
    """去掉 OCR/导出过程中混入的「扫描文档」「第 N 页」等元信息行。"""
    lines = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s:
            lines.append(ln)
            continue
        if s in ("扫描文档", "扫描表格", "扫描图"):
            continue
        if re.fullmatch(r"第\s*\d+\s*页", s):
            continue
        if re.fullmatch(r"#{1,6}\s*扫描文档", s):
            continue
        if re.fullmatch(r"#{1,6}\s*第\s*\d+\s*页", s):
            continue
        lines.append(ln)
    return "\n".join(lines).strip()


def _merge_ocr_chunks(text: str) -> str:
    """多图 OCR 用 --- 分页，实际是同一文档：合并成连续正文，不插入分页元信息。"""
    chunks = [c.strip() for c in re.split(r"(?m)^\s*---\s*$", text or "")]
    chunks = [
        _strip_scan_meta_noise(c)
        for c in chunks
        if c and not _ocr_is_layout_shell(c)
    ]
    chunks = [c for c in chunks if c]
    if not chunks:
        cleaned = _strip_scan_meta_noise(text or "")
        return cleaned if cleaned and not _ocr_is_layout_shell(cleaned) else ""
    return "\n\n".join(chunks)


def _write_docx(
    text: str,
    out: Path,
    *,
    title: str = "扫描文档",
    page_images: Optional[Sequence[Image.Image]] = None,
    embed_images: bool = False,
) -> Path:
    """按 Markdown/HTML 结构写入 Word。

    - 不加「扫描文档」「第 N 页」等合成标题；原文有标题才保留。
    - 多图拆页在内容上视为连续文档，合并正文，不强制分页符。
    - embed_images=True 时才贴整页扫描图（证书/点名附图/OCR 失败）。
    """
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Cm, Inches, Pt

    doc = Document()
    section = doc.sections[0]
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(2.2)
    section.right_margin = Cm(2.2)

    style = doc.styles["Normal"]
    style.font.name = "宋体"
    style.font.size = Pt(11)
    style._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")

    # 不写合成大标题（title 多为文件名/「扫描文档」）
    _ = title  # 保留参数兼容调用方

    pages = list(page_images or [])
    body = _merge_ocr_chunks(text or "")

    if embed_images and pages:
        usable_width = max(
            1.0,
            float(section.page_width - section.left_margin - section.right_margin) / 914400.0,
        )
        for i, im in enumerate(pages):
            buf = io.BytesIO()
            im.convert("RGB").save(buf, format="JPEG", quality=92)
            buf.seek(0)
            try:
                doc.add_picture(buf, width=Inches(min(6.3, usable_width)))
            except Exception:
                buf.seek(0)
                doc.add_picture(buf)
            if i < len(pages) - 1:
                doc.add_paragraph("")
    elif body:
        _write_docx_body(doc, body)
    elif pages:
        usable_width = max(
            1.0,
            float(section.page_width - section.left_margin - section.right_margin) / 914400.0,
        )
        for i, im in enumerate(pages):
            buf = io.BytesIO()
            im.convert("RGB").save(buf, format="JPEG", quality=92)
            buf.seek(0)
            try:
                doc.add_picture(buf, width=Inches(min(6.3, usable_width)))
            except Exception:
                buf.seek(0)
                doc.add_picture(buf)
            if i < len(pages) - 1:
                doc.add_paragraph("")
    else:
        _write_docx_body(doc, text or "")

    out = ensure_unique(out)
    doc.save(str(out))
    return out


def _write_pdf_images(images: Sequence[Image.Image], out: Path, *, dpi: float = 200.0) -> Path:
    """影像 PDF：每页一张扫描图，**等比居中放進标准 A4 页面**。

    为什么不直接按原图尺寸写页：一张 3417px 宽的证书会落成 17.08×11.97 英寸的页面
    （A4 才 11.69×8.27 英寸）。页面比 A4 大一圈，查看/打印时会被缩放并留出莫名其妙的
    白边，用户看到的就是「证书没对正」。等比缩放 + 居中即可，绝不做非等比拉伸。
    """
    out = ensure_unique(out)
    pages = [im.convert("RGB") for im in images]
    if not pages:
        raise ValueError("无页面可写 PDF")

    a4_short = int(round(8.27 * dpi))   # A4 短边 210mm
    a4_long = int(round(11.69 * dpi))   # A4 长边 297mm
    margin_ratio = 0.96                 # 四周留 2% 白边，避免贴边被裁

    laid: List[Image.Image] = []
    for img in pages:
        pw, ph = (a4_long, a4_short) if img.width >= img.height else (a4_short, a4_long)
        canvas = Image.new("RGB", (pw, ph), "white")
        scale = min((pw * margin_ratio) / float(img.width), (ph * margin_ratio) / float(img.height))
        nw, nh = max(1, int(round(img.width * scale))), max(1, int(round(img.height * scale)))
        if (nw, nh) != img.size:
            img = img.resize((nw, nh), Image.Resampling.LANCZOS)
        canvas.paste(img, ((pw - nw) // 2, (ph - nh) // 2))
        laid.append(canvas)

    first, rest = laid[0], laid[1:]
    first.save(str(out), "PDF", save_all=bool(rest), append_images=rest, resolution=dpi)
    return out


def _write_md(text: str, out: Path, *, title: str = "扫描文档") -> Path:
    out = ensure_unique(out)
    body = text.strip()
    if not body.startswith("#"):
        body = f"# {title}\n\n{body}"
    out.write_text(body + "\n", encoding="utf-8")
    return out


def _write_txt(text: str, out: Path) -> Path:
    out = ensure_unique(out)
    plain = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    plain = re.sub(r"^\|\s*[-:| ]+\|\s*$", "", plain, flags=re.M)
    plain = plain.replace("|", "\t")
    out.write_text(plain.strip() + "\n", encoding="utf-8")
    return out


def _write_html(text: str, out: Path, *, title: str = "扫描文档") -> Path:
    """轻量 Markdown → HTML（标题/段落/列表/表格）。"""
    import html as html_lib

    lines = text.replace("\r\n", "\n").split("\n")
    chunks: List[str] = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'>",
        f"<title>{html_lib.escape(title)}</title>",
        "<style>body{font-family:SimSun,serif;max-width:860px;margin:2rem auto;line-height:1.7;padding:0 1rem}"
        "table{border-collapse:collapse;width:100%;margin:1em 0}td,th{border:1px solid #333;padding:.35em .6em}"
        "h1,h2,h3{font-family:SimHei,sans-serif}pre{white-space:pre-wrap}</style></head><body>",
    ]
    i = 0
    n = len(lines)
    in_ul = in_ol = False

    def close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            chunks.append("</ul>")
            in_ul = False
        if in_ol:
            chunks.append("</ol>")
            in_ol = False

    while i < n:
        s = lines[i].strip()
        if not s:
            close_lists()
            i += 1
            continue
        if s == "---":
            close_lists()
            chunks.append("<hr>")
            i += 1
            continue
        if _is_md_table_row(s):
            close_lists()
            rows: List[List[str]] = []
            while i < n and _is_md_table_row(lines[i].strip()):
                if not _is_md_table_sep(lines[i]):
                    rows.append(_parse_table_row(lines[i]))
                i += 1
            chunks.append("<table>")
            for ri, row in enumerate(rows):
                tag = "th" if ri == 0 else "td"
                cells = "".join(f"<{tag}>{html_lib.escape(c)}</{tag}>" for c in row)
                chunks.append(f"<tr>{cells}</tr>")
            chunks.append("</table>")
            continue
        m = re.match(r"^(#{1,3})\s+(.+)$", s)
        if m:
            close_lists()
            lv = len(m.group(1))
            chunks.append(f"<h{lv}>{html_lib.escape(m.group(2))}</h{lv}>")
            i += 1
            continue
        m_ul = re.match(r"^[-*•]\s+(.+)$", s)
        if m_ul:
            if in_ol:
                chunks.append("</ol>")
                in_ol = False
            if not in_ul:
                chunks.append("<ul>")
                in_ul = True
            chunks.append(f"<li>{html_lib.escape(m_ul.group(1))}</li>")
            i += 1
            continue
        m_ol = re.match(r"^\d+[.)、]\s*(.+)$", s)
        if m_ol:
            if in_ul:
                chunks.append("</ul>")
                in_ul = False
            if not in_ol:
                chunks.append("<ol>")
                in_ol = True
            chunks.append(f"<li>{html_lib.escape(m_ol.group(1))}</li>")
            i += 1
            continue
        close_lists()
        chunks.append(f"<p>{html_lib.escape(s)}</p>")
        i += 1

    close_lists()
    chunks.append("</body></html>")
    out = ensure_unique(out)
    out.write_text("\n".join(chunks), encoding="utf-8")
    return out


def _extract_markdown_table_rows(text: str) -> List[List[str]]:
    """从 OCR Markdown 中抽出最大的一张管道表（跳过分隔行）。"""
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    best: List[List[str]] = []
    cur: List[List[str]] = []
    for ln in lines:
        s = ln.strip()
        if "|" in s and s.count("|") >= 2:
            # 分隔行 |---|---|
            if re.match(r"^\|?[\s\-:|]+\|?$", s):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if cells:
                cur.append(cells)
            continue
        if cur:
            if len(cur) > len(best):
                best = cur
            cur = []
    if cur and len(cur) > len(best):
        best = cur
    return best


def _best_table_rows(ocr_text: str) -> List[List[str]]:
    """优先 HTML 表，其次 Markdown 表；多表时取行列最多者。"""
    html_tables = _extract_html_table_matrices(ocr_text or "")
    best: List[List[str]] = []
    for rows in html_tables:
        if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
            score = len(rows) * max(len(r) for r in rows)
            best_score = len(best) * max((len(r) for r in best), default=1) if best else 0
            if score > best_score:
                best = rows
    if best:
        return best
    md = _extract_markdown_table_rows(ocr_text or "")
    if len(md) >= 2 and max(len(r) for r in md) >= 2:
        return md
    return []


def _write_xlsx_from_ocr(ocr_text: str, out: Path, *, title: str = "扫描表格") -> Path:
    """OCR 正文 → Excel（HTML 表优先，拒绝空壳版面 HTML）。"""
    from vendor.ai_text_cleaner import parse_table_lines, write_xlsx_smart_bytes, write_xlsx_table_bytes

    if _ocr_is_layout_shell(ocr_text or ""):
        raise RuntimeError("表格 OCR 未识别出有效内容（空壳版面），请重试或换更清晰截图")

    rows = _best_table_rows(ocr_text or "")
    if rows:
        data = write_xlsx_table_bytes(title, rows)
    else:
        # 去掉纯 HTML 标签后再尝试分行解析，避免把 <p>html</p> 写进单元格
        cleaned = re.sub(r"(?is)<[^>]+>", "\n", ocr_text or "")
        cleaned = re.sub(r"\n{2,}", "\n", cleaned).strip()
        parsed = parse_table_lines(cleaned)
        if max((len(r) for r in parsed), default=1) >= 2 and len(parsed) >= 2:
            data = write_xlsx_table_bytes(title, parsed)
        else:
            data = write_xlsx_smart_bytes(title, cleaned or ocr_text or "")
    out = ensure_unique(out)
    out.write_bytes(data)
    return out


# ─── 主入口 ───────────────────────────────────────────────────


def scan_document(
    file_path: str,
    output_format: str = "docx",
    requirement: str = "",
    enhance_mode: str = "document",
    ocr: bool = True,
) -> dict:
    """
    将拍照/截图扫描成文档、证书图或 Excel 表格。

    - enhance_mode: document | photo | certificate
    - output_format: docx|pdf|md|txt|html|image|xlsx|both|all
    - 证书/证件：默认彩色裁边并导出 JPG/PNG
    - 图片表格→Excel：OCR 后导出 .xlsx
    """
    req = requirement or ""
    cert = _is_certificate_intent(req, output_format) or enhance_mode == "certificate"
    formats = _parse_formats(req, output_format)
    if cert and "image" not in formats and not (formats & {"docx", "md", "txt", "html", "xlsx"}):
        formats.add("image")

    want_ocr = ocr
    if any(k in req for k in ("只要图", "不要字", "影像pdf", "不识别", "只要影像", "只要图片")):
        want_ocr = False
        keep = formats & {"image", "pdf"}
        formats = keep or ({"image"} if cert else {"pdf"})

    emode = _resolve_enhance_mode(
        requirement=req,
        output_format=output_format or "",
        enhance_mode=enhance_mode,
        formats=formats,
        certificate=cert,
    )

    need_text = bool(formats & {"docx", "md", "txt", "html", "xlsx"})
    # 影像 PDF / 证书图不需要 OCR；表格 Excel 必须 OCR
    if "xlsx" in formats:
        want_ocr = True
    elif emode in ("certificate", "photo") and not need_text:
        want_ocr = False
    paths = _collect_images(file_path)

    enhanced: List[Image.Image] = []
    deskew_metas: List[Dict[str, Any]] = []
    for p in paths:
        with Image.open(p) as im:
            page, meta = prepare_scan_page(im, mode=emode, certificate=cert or emode == "certificate")
            enhanced.append(page)
            deskew_metas.append(meta)

    default_stem = "证书" if cert else ("扫描表格" if "xlsx" in formats else "扫描文档")
    stem = safe_stem(paths[0].stem if len(paths) == 1 else default_stem, default_stem)
    out_dir = Path(DOWNLOAD_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    img_ext = _image_ext_from_requirement(req, output_format)
    img_label = "证书" if cert else "扫描图"

    preview = ensure_unique(out_dir / f"{stem}_增强.jpg")
    enhanced[0].save(str(preview), "JPEG", quality=94)

    ocr_text = ""
    ocr_error = ""
    ocr_task = "table" if "xlsx" in formats else "document"
    if want_ocr and need_text:
        try:
            ocr_text = _ocr_vision(enhanced, task=ocr_task)
            if "xlsx" in formats and (
                _ocr_is_layout_shell(ocr_text) or not _best_table_rows(ocr_text)
            ):
                # 空壳或抽不出表：再强制 table 一轮
                ocr_text = _ocr_vision(enhanced, task="table")
        except Exception as e:
            ocr_error = str(e)
            if "xlsx" in formats:
                ocr_error = ocr_error + "；表格 OCR 失败，未能生成 Excel。"
            else:
                keep = formats & {"pdf", "image"}
                formats = keep or ({"image"} if cert else {"pdf"})
                ocr_error = ocr_error + ("；已降级为证书图片。" if cert else "；已降级为影像 PDF。")

    downloads: List[Dict[str, Any]] = []
    results: Dict[str, Any] = {
        "ok": True,
        "pages": len(enhanced),
        "enhance_mode": emode,
        "formats": sorted(formats),
        "deskew": deskew_metas,
        "preview": public_result(preview),
        "ocr": bool(ocr_text),
        "structure_preserved": True,
        "certificate": cert,
    }
    if ocr_error:
        results["ocr_warning"] = ocr_error

    title = stem.replace("_", " ")

    def _add(key: str, path: Path) -> None:
        info = public_result(path)
        downloads.append(info)
        results[key] = info
        if "filename" not in results:
            results["filename"] = info["filename"]
            results["download_path"] = info["download_path"]
            results["size"] = info["size"]

    if "xlsx" in formats and ocr_text:
        try:
            _add(
                "xlsx",
                _write_xlsx_from_ocr(ocr_text, out_dir / f"{stem}_表格.xlsx", title=title),
            )
        except Exception as e:
            ocr_error = (ocr_error + "；" if ocr_error else "") + str(e)
            results["ocr_warning"] = ocr_error
            results["ok"] = False
    if "docx" in formats:
        # Word：默认只写结构化 OCR 正文（多页按序分页）；证书/点名附图才贴整页图
        embed = _want_embed_scan_images(req, cert=cert, ocr_text=ocr_text or "")
        _add(
            "docx",
            _write_docx(
                ocr_text or "",
                out_dir / f"{stem}_扫描.docx",
                title=title,
                page_images=enhanced,
                embed_images=embed,
            ),
        )
    if "md" in formats and ocr_text:
        _add("markdown", _write_md(ocr_text, out_dir / f"{stem}_扫描.md", title=title))
    if "txt" in formats and ocr_text:
        _add("txt", _write_txt(ocr_text, out_dir / f"{stem}_扫描.txt"))
    if "html" in formats and ocr_text:
        _add("html", _write_html(ocr_text, out_dir / f"{stem}_扫描.html", title=title))
    if "pdf" in formats:
        _add("pdf", _write_pdf_images(enhanced, out_dir / f"{stem}_扫描.pdf"))
    if "image" in formats:
        img_paths = _write_scan_images(
            enhanced, out_dir, stem, ext=img_ext, label=img_label
        )
        image_infos = []
        for ip in img_paths:
            info = public_result(ip)
            downloads.append(info)
            image_infos.append(info)
            if "filename" not in results:
                results["filename"] = info["filename"]
                results["download_path"] = info["download_path"]
                results["size"] = info["size"]
        results["image"] = image_infos[0] if len(image_infos) == 1 else image_infos
        if cert:
            results["certificate_image"] = results["image"]

    # 预览图仅作内部 preview，不塞进 downloads，避免 Excel/Word 任务多出空「下载:」和 _增强.jpg
    if not downloads and preview.exists():
        downloads.append(public_result(preview))
    results["downloads"] = downloads
    names = "、".join(d["filename"] for d in downloads if d.get("filename"))
    deskew_note = ""
    modes = {m.get("deskew") for m in deskew_metas}
    if modes - {"none"}:
        deskew_note = "，已纠偏裁边"
    kind = "证书" if cert else f"{len(enhanced)} 页"
    results["text_preview"] = (ocr_text[:500] + ("…" if len(ocr_text) > 500 else "")) if ocr_text else ""
    results["message"] = (
        f"已处理{kind}（{emode} 增强{deskew_note}）"
        + ("，版面结构保真 OCR 完成。" if ocr_text else "。")
        + (f" 格式：{', '.join(sorted(formats))}。" if formats else "")
        + (f" 下载：{names}" if names else "")
    )
    results["report"] = results["message"]
    if ocr_text:
        results["report"] += f"\n\n---\n\n{ocr_text[:3000]}"
    return results
