"""本地文件与路径辅助（不依赖女娲）"""
from __future__ import annotations

import re
import shutil
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from config import DOWNLOAD_DIR, UPLOAD_DIR, WORKSPACE

# 工具普遍依赖 ZIP/.docx：尽早注册 cp437 等编码，避免 Linux 精简环境报 unknown encoding
try:
    from services.codec_fix import ensure_zip_codecs

    ensure_zip_codecs()
except Exception:
    pass


# 常见文档/图片/音频后缀：safe_stem / 落盘命名时反复剥离，避免 .docx.docx / .mp3.m4a.m4a
_KNOWN_FILE_SUFFIXES = (
    ".docx",
    ".doc",
    ".pdf",
    ".pptx",
    ".ppt",
    ".xlsx",
    ".xls",
    ".html",
    ".htm",
    ".md",
    ".txt",
    ".zip",
    ".json",
    ".csv",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".mp3",
    ".m4a",
    ".aac",
    ".wav",
    ".flac",
    ".ogg",
    ".wma",
    ".opus",
)


def strip_known_suffixes(name: str) -> str:
    """去掉文件名末尾连续的已知扩展名（含重复 .docx.docx）。"""
    base = Path((name or "").strip()).name
    if not base:
        return ""
    lower = base.lower()
    changed = True
    while changed:
        changed = False
        for suf in _KNOWN_FILE_SUFFIXES:
            if lower.endswith(suf) and len(base) > len(suf):
                base = base[: -len(suf)]
                lower = base.lower()
                changed = True
                break
    return base.strip("._") or ""


def ensure_unique(path: Path) -> Path:
    """同名时追加 _2、_3…，不用随机编码。落盘前规范化重复扩展名。"""
    # 规范化：foo.docx.docx → foo.docx
    suffix = (path.suffix or "").lower()
    bare = strip_known_suffixes(path.name)
    if bare and suffix:
        path = path.with_name(f"{bare}{suffix}")
    elif bare and not suffix:
        path = path.with_name(bare)

    if not path.exists():
        return path
    stem, suf = strip_known_suffixes(path.name) or path.stem, path.suffix
    parent = path.parent
    n = 2
    while True:
        cand = parent / f"{stem}_{n}{suf}"
        if not cand.exists():
            return cand
        n += 1
        if n > 9999:
            return parent / f"{stem}_{n}{suf}"


def safe_stem(name: str, fallback: str = "output") -> str:
    """保留中文/字母数字的可读主文件名（不含任何已知扩展名）。"""
    raw = (name or "").strip() or fallback
    stem = strip_known_suffixes(raw) or Path(raw).stem
    stem = re.sub(r"[^\w.\u4e00-\u9fff\-]+", "_", stem).strip("._")
    # 正则保留了点号时再剥一轮，防止残留 .docx
    stem = strip_known_suffixes(stem) or stem
    return stem or fallback


# 常见数据集关键词 → 英文文件名片段
_CN_EN_KEYWORDS = {
    "猫": "cat",
    "狗": "dog",
    "鸟": "bird",
    "花": "flower",
    "树": "tree",
    "车": "car",
    "汽车": "car",
    "人": "person",
    "人脸": "face",
    "动物": "animal",
    "植物": "plant",
    "建筑": "building",
    "风景": "landscape",
    "食物": "food",
    "水果": "fruit",
    "苹果": "apple",
    "香蕉": "banana",
    "飞机": "airplane",
    "船": "ship",
    "自行车": "bike",
    "摩托车": "motorcycle",
    "公交": "bus",
    "火车": "train",
    "马": "horse",
    "羊": "sheep",
    "牛": "cow",
    "熊": "bear",
    "斑马": "zebra",
    "长颈鹿": "giraffe",
    "大象": "elephant",
    "老虎": "tiger",
    "狮子": "lion",
    "熊猫": "panda",
    "兔子": "rabbit",
    "鱼": "fish",
    "蝴蝶": "butterfly",
    "蜜蜂": "bee",
}


def english_slug(text: str, *, fallback: str = "item") -> str:
    """把关键词转成英文文件名片段：猫→cat，已是英文则小写保留。"""
    raw = (text or "").strip()
    if not raw:
        return fallback
    # 已是纯英文/数字
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]*", raw):
        return raw.lower().replace("-", "_")
    # 整词映射（长词优先）
    if raw in _CN_EN_KEYWORDS:
        return _CN_EN_KEYWORDS[raw]
    # 多关键词串：猫_狗 / 猫,狗
    parts = re.split(r"[,，;；|/\s_、\-]+", raw)
    parts = [p for p in parts if p]
    if len(parts) > 1:
        return "_".join(english_slug(p, fallback="x") for p in parts) or fallback
    # 短语：先匹配已知长词再逐字
    rest = raw
    out: list[str] = []
    keys = sorted(_CN_EN_KEYWORDS.keys(), key=len, reverse=True)
    while rest:
        hit = False
        for k in keys:
            if rest.startswith(k):
                out.append(_CN_EN_KEYWORDS[k])
                rest = rest[len(k) :]
                hit = True
                break
        if hit:
            continue
        ch = rest[0]
        rest = rest[1:]
        if re.match(r"[A-Za-z0-9]", ch):
            out.append(ch.lower())
        # 跳过未映射中文/符号
    slug = "_".join(x for x in out if x)
    slug = re.sub(r"_+", "_", slug).strip("_")
    return slug or fallback


def dataset_zip_stem(queries: list, name: str = "") -> str:
    """数据集 ZIP 主名：dataset_cat_dog（英文规范）。"""
    custom = (name or "").strip()
    if custom:
        stem = Path(custom).stem
        if re.search(r"[\u4e00-\u9fff]", stem):
            return f"dataset_{english_slug(stem)}"
        slug = english_slug(stem, fallback="dataset")
        return slug if slug.startswith("dataset") else f"dataset_{slug}"
    parts = [english_slug(str(q)) for q in (queries or []) if str(q).strip()]
    parts = [p for p in parts if p]
    body = "_".join(parts) if parts else "dataset"
    return f"dataset_{body}" if not body.startswith("dataset") else body


def ensure_filename_ext(filename: str, default_ext: str = ".md") -> str:
    """保证落盘文件名带扩展名，避免浏览器把无后缀文件显示成异常「打开文件」。"""
    name = Path((filename or "").strip() or "output").name
    name = re.sub(r"[^\w.\u4e00-\u9fff\-]+", "_", name).strip("._") or "output"
    ext = (default_ext or ".md").strip()
    if not ext.startswith("."):
        ext = "." + ext
    # 先剥光已知后缀，再统一补上目标扩展名（杜绝 .docx.docx / .docx.md.docx）
    bare = strip_known_suffixes(name) or "output"
    return f"{bare}{ext}"


def resolve_local_path(path_or_name: str) -> Path:
    text = (path_or_name or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("文件路径为空")
    p = Path(text)
    if p.is_file():
        return p.resolve()
    # 打开的文件夹工作区优先
    try:
        from config import current_request_project_id, current_request_user_id
        from services.user_project import load_meta

        uid = current_request_user_id()
        pid = current_request_project_id()
        if uid is not None and pid:
            meta = load_meta(int(uid), pid)
            if meta and meta.get("path"):
                root = Path(meta["path"])
                for cand in (root / text, root / Path(text).name):
                    if cand.is_file():
                        return cand.resolve()
                    # 相对 workspace/users/.../projects/id/xxx
                    rel = text.replace("\\", "/")
                    marker = f"/projects/{pid}/"
                    if marker in rel:
                        tail = rel.split(marker, 1)[-1]
                        c2 = root / tail
                        if c2.is_file():
                            return c2.resolve()
    except Exception:
        pass
    for base in (
        UPLOAD_DIR,
        DOWNLOAD_DIR,
        WORKSPACE / "uploads",
        WORKSPACE / "downloads",
        WORKSPACE,
    ):
        try:
            root = Path(str(base))
        except Exception:
            continue
        cand = (root / text).resolve()
        if cand.is_file():
            return cand
        cand2 = (root / Path(text).name).resolve()
        if cand2.is_file():
            return cand2
    raise FileNotFoundError(f"找不到文件: {text}")


def save_bytes(
    data: bytes,
    filename: str,
    folder: Optional[Path] = None,
    *,
    default_ext: str = ".md",
) -> Path:
    folder = folder or DOWNLOAD_DIR
    folder.mkdir(parents=True, exist_ok=True)
    safe = ensure_filename_ext(filename, default_ext)
    out = ensure_unique(folder / safe)
    out.write_bytes(data)
    return out


def copy_to_downloads(src: Path, new_name: Optional[str] = None) -> Path:
    name = new_name or src.name
    out = ensure_unique(DOWNLOAD_DIR / name)
    shutil.copy2(src, out)
    return out


def download_url_to_uploads(url: str, filename: Optional[str] = None) -> Path:
    req = Request(url, headers={"User-Agent": "YunZhanAgent/1.0"})
    with urlopen(req, timeout=120) as resp:
        data = resp.read()
        cd = resp.headers.get("Content-Disposition") or ""
    name = filename
    if not name:
        m = re.search(r'filename="?([^";]+)"?', cd)
        if m:
            name = m.group(1)
        else:
            name = Path(urlparse(url).path).name or f"download_{uuid.uuid4().hex[:8]}"
    return save_bytes(data, name, UPLOAD_DIR)


def public_result(path: Path) -> dict:
    path = path.resolve()
    return {
        "ok": True,
        "filename": path.name,
        "download_path": str(path),
        "size": path.stat().st_size if path.is_file() else 0,
    }
