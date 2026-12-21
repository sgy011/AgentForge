# -*- coding: utf-8 -*-
"""AI Wiki 正文中英互译（展示层）。

使用公开机器翻译（非大模型），全文送译、不截断；分块 + 本地缓存加速切换。
默认经 translators（bing/alibaba，国内可达）；回退 MyMemory / Google。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 机翻：内存缓存 + 大包并行，压低首屏延迟
_CHUNK_CHARS = 1200
_MAX_WORKERS = int(os.environ.get("WIKI_MT_WORKERS") or "6")
_CACHE_VER = "mt21"
_UA = (
    "Mozilla/5.0 (compatible; AgentForge-WikiTranslate/3.3; +local; research)"
)
_MM_MAX = 450
_MM_LOCK = threading.Lock()
_MM_MIN_INTERVAL = 0.45
_mm_last_at = 0.0
_TS_LOCK = threading.Lock()
_TS_MIN_INTERVAL = float(os.environ.get("WIKI_MT_TS_INTERVAL") or "0.05")
_ts_last_at = 0.0
_PACK_CHARS = int(os.environ.get("WIKI_MT_PACK_CHARS") or "1600")
_MEM_CACHE_MAX = int(os.environ.get("WIKI_MT_MEM_CACHE") or "4000")
_mem_cache: Dict[str, str] = {}
_mem_lock = threading.Lock()
# 占位符用纯字母数字，降低机翻插入空格/改写概率
_HOLD_FMT = "ZHOLD{0}Z"
_HOLD_RE = re.compile(r"ZHOLD(\d+)Z", re.I)


def _cache_dir() -> Path:
    try:
        from config import KB_DOCS_DIR

        root = Path(KB_DOCS_DIR)
    except Exception:
        root = Path(__file__).resolve().parent.parent / "workspace" / "zsk"
    d = root / ".translate_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_key(path: str, target: str, title: str, markdown: str) -> str:
    h = hashlib.sha256(
        f"{_CACHE_VER}\n{path}\n{target}\n{title}\n{markdown}".encode(
            "utf-8", errors="ignore"
        )
    ).hexdigest()[:40]
    return f"{_CACHE_VER}_{target}_{h}"


def detect_primary_lang(text: str) -> str:
    s = text or ""
    cjk = len(_CJK_RE.findall(s))
    latin = len(re.findall(r"[A-Za-z]", s))
    if cjk >= 20 and cjk >= latin * 0.35:
        return "zh"
    if latin >= 40 and cjk < 8:
        return "en"
    if cjk > latin:
        return "zh"
    return "en"


def _split_front_body(md: str) -> tuple[str, str]:
    text = md or ""
    if text.startswith("---"):
        m = re.match(r"^---\s*\n.*?\n---\s*\n?", text, re.S)
        if m:
            return text[: m.end()], text[m.end() :]
    return "", text


def _restore_held(text: str, held: List[str]) -> str:
    s = text or ""

    def repl(m: re.Match) -> str:
        i = int(m.group(1))
        if 0 <= i < len(held):
            return held[i]
        return m.group(0)

    s = re.sub(
        r"Z\s*HOLD\s*(\d+)\s*Z",
        lambda m: held[int(m.group(1))] if int(m.group(1)) < len(held) else m.group(0),
        s,
        flags=re.I,
    )
    s = _HOLD_RE.sub(repl, s)
    return s


def _protect_inline_shallow(text: str) -> Tuple[str, List[str]]:
    held: List[str] = []

    def hold(m: re.Match) -> str:
        held.append(m.group(0))
        return _HOLD_FMT.format(len(held) - 1)

    s = text or ""
    s = re.sub(r"`[^`\n]+`", hold, s)
    s = re.sub(r"https?://[^\s)\]>\"']+", hold, s)
    return s, held


def _protect_inline(text: str, *, start: int = 0) -> Tuple[str, List[str]]:
    """保护行内代码/链接/URL；短粗体整段冻结；长粗体只冻标记。

    start: 占位符起始编号，避免与外层已占用的 ZHOLDnZ 冲突。
    """
    held: List[str] = []

    def hold_lit(s: str) -> str:
        held.append(s)
        return _HOLD_FMT.format(start + len(held) - 1)

    def hold_m(m: re.Match) -> str:
        held.append(m.group(0))
        return _HOLD_FMT.format(start + len(held) - 1)

    s = text or ""
    # 先把已有外层占位打成临时标记，避免被行内规则误伤/重编号
    preexisting: List[str] = []

    def stash_existing(m: re.Match) -> str:
        preexisting.append(m.group(0))
        return f"ZPRE{len(preexisting) - 1}Z"

    s = _HOLD_RE.sub(stash_existing, s)

    s = re.sub(r"`[^`\n]+`", hold_m, s)
    s = re.sub(r"!\[[^\]]*\]\([^)]+\)", hold_m, s)
    s = re.sub(r"\[[^\]]*\]\([^)]+\)", hold_m, s)
    s = re.sub(r"https?://[^\s)\]>\"']+", hold_m, s)

    def bold_star(m: re.Match) -> str:
        inner = m.group(1)
        if len(inner) <= 40 or _CJK_RE.search(inner):
            return hold_m(m)
        return hold_lit("**") + inner + hold_lit("**")

    def bold_under(m: re.Match) -> str:
        inner = m.group(1)
        if len(inner) <= 40 or _CJK_RE.search(inner):
            return hold_m(m)
        return hold_lit("__") + inner + hold_lit("__")

    def ital_star(m: re.Match) -> str:
        return hold_lit("*") + m.group(1) + hold_lit("*")

    def ital_under(m: re.Match) -> str:
        return hold_lit("_") + m.group(1) + hold_lit("_")

    s = re.sub(r"\*\*([^*\n]+?)\*\*", bold_star, s)
    s = re.sub(r"__([^_\n]+?)__", bold_under, s)
    s = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", ital_star, s)
    s = re.sub(r"(?<!_)_([^_\n]+?)_(?!_)", ital_under, s)

    def unstash(m: re.Match) -> str:
        return preexisting[int(m.group(1))]

    s = re.sub(r"ZPRE(\d+)Z", unstash, s)
    return s, held


def _repair_markdown_artifacts(text: str) -> str:
    """修复机翻拆散标记；空白只匹配行内，绝不跨行合并。"""
    s = text or ""
    sp = r"[^\S\n]+"  # 行内空白（不含换行）
    # * *text* * → **text**
    s = re.sub(rf"\*{sp}\*{sp}?([^*\n]+?){sp}?\*{sp}\*", r"**\1**", s)
    s = re.sub(rf"\*{sp}\*([^*\n]+?)\*{sp}\*", r"**\1**", s)
    s = re.sub(rf"_{sp}_{sp}?([^_\n]+?){sp}?_{sp}_", r"__\1__", s)
    # 机翻在 **/__ 内侧插空格
    s = re.sub(rf"\*\*{sp}([\u4e00-\u9fff])", r"**\1", s)
    s = re.sub(rf"([：:\u4e00-\u9fff]){sp}\*\*", r"\1**", s)
    s = re.sub(rf"([A-Za-z0-9]){sp}\*\*([\u4e00-\u9fff])", r"\1**\2", s)
    s = re.sub(rf"([A-Za-z0-9]){sp}([：:])\*\*", r"\1\2**", s)
    s = re.sub(rf"__{sp}([\u4e00-\u9fff])", r"__\1", s)
    s = re.sub(rf"([：:\u4e00-\u9fff]){sp}__", r"\1__", s)
    # 行首 # # Title → ## Title
    s = re.sub(r"^(?:#\s){5}#\s*", "###### ", s, flags=re.M)
    s = re.sub(r"^(?:#\s){4}#\s*", "##### ", s, flags=re.M)
    s = re.sub(r"^(?:#\s){3}#\s*", "#### ", s, flags=re.M)
    s = re.sub(r"^(?:#\s){2}#\s*", "### ", s, flags=re.M)
    s = re.sub(r"^#\s+#\s*", "## ", s, flags=re.M)
    s = re.sub(r"^(#{1,6})([^\s#])", r"\1 \2", s, flags=re.M)
    # 同一行内误粘二级+标题：智能体## 核心 → 智能体\n\n## 核心（不含单 #，避免误伤）
    s = re.sub(
        r"([^\n#])(#{2,6})[^\S\n]*([\u4e00-\u9fffA-Za-z])",
        r"\1\n\n\2 \3",
        s,
    )
    # 链接空格：[text] (url) → [text](url)（仅行内）
    s = re.sub(rf"\]{sp}\(", "](", s)
    s = re.sub(rf"^(\s*)\*{sp}\*\*", r"\1* **", s, flags=re.M)
    s = re.sub(r"\n{4,}", "\n\n\n", s)
    return s


def _line_already_target(line: str, target: str) -> bool:
    """行已是目标语言 / 无可译英文时跳过机翻。"""
    plain = _HOLD_RE.sub("", line or "")
    plain = re.sub(r"https?://\S+", "", plain)
    plain = re.sub(r"`[^`]+`", "", plain)
    cjk = len(_CJK_RE.findall(plain))
    latin = len(re.findall(r"[A-Za-z]", plain))
    words = re.findall(r"[A-Za-z]{3,}", plain)
    if target == "zh":
        if not words:
            return True
        # 多个占位 + 少量英文残留（如 **Stars**：5886 **Language**：Python）
        if len(_HOLD_RE.findall(line or "")) >= 2 and latin <= 20 and len(words) <= 3:
            return True
        if cjk >= 4 and cjk >= latin:
            return True
        if cjk >= 2 and latin <= 6:
            return True
        return False
    if target == "en":
        if latin >= 12 and cjk <= 2:
            return True
        if latin >= 4 and cjk == 0:
            return True
        return False
    return False


def _split_chunks(text: str, limit: int = _CHUNK_CHARS) -> List[str]:
    raw = text or ""
    if len(raw) <= limit:
        return [raw] if raw else []
    parts = re.split(r"(\n\s*\n)", raw)
    chunks: List[str] = []
    buf = ""

    def flush() -> None:
        nonlocal buf
        if buf:
            chunks.append(buf)
            buf = ""

    def append_piece(piece: str) -> None:
        nonlocal buf
        if not piece:
            return
        if len(buf) + len(piece) <= limit:
            buf += piece
            return
        flush()
        if len(piece) <= limit:
            buf = piece
            return
        segs = piece.split("\n")
        for li, line in enumerate(segs):
            seg = line + ("\n" if li < len(segs) - 1 else "")
            if len(buf) + len(seg) > limit and buf:
                flush()
            if len(seg) > limit:
                i = 0
                while i < len(seg):
                    end = min(i + limit, len(seg))
                    m = re.search(r"ZHOLD\d+Z", seg[max(0, end - 12) : end + 12], flags=re.I)
                    if m:
                        abs_start = max(0, end - 12) + m.start()
                        abs_end = max(0, end - 12) + m.end()
                        if abs_start < end < abs_end:
                            end = abs_end
                    flush()
                    chunks.append(seg[i:end])
                    i = end
                buf = ""
            else:
                buf += seg

    for part in parts:
        append_piece(part)
    flush()
    return chunks


def _http_get_json(url: str, *, timeout: float = 12.0) -> Any:
    req = Request(url, headers={"User-Agent": _UA, "Accept": "*/*"})
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore") or "null")


def _map_lang_google(code: str) -> str:
    c = (code or "").lower()
    if c in ("zh", "zh-cn", "zh_cn", "cn"):
        return "zh-CN"
    if c.startswith("en"):
        return "en"
    return c or "auto"


def _map_lang_mm(code: str) -> str:
    c = (code or "").lower()
    if c in ("zh", "zh-cn", "zh_cn", "cn", "zh-hans"):
        return "zh-CN"
    if c.startswith("en"):
        return "en"
    if c in ("auto", "mixed", ""):
        return "autodetect"
    return c


def _google_translate_chunk(text: str, *, sl: str, tl: str, timeout: float = 3.0) -> str:
    if not (text or "").strip():
        return text
    url = (
        "https://translate.googleapis.com/translate_a/single"
        f"?client=gtx&sl={quote(sl)}&tl={quote(tl)}&dt=t&q={quote(text)}"
    )
    data = _http_get_json(url, timeout=timeout)
    if not isinstance(data, list) or not data:
        raise RuntimeError("google empty")
    parts = data[0] or []
    out = "".join((seg[0] or "") for seg in parts if isinstance(seg, list) and seg)
    if not out.strip():
        raise RuntimeError("google empty text")
    return out


def _mymemory_translate_chunk(text: str, *, sl: str, tl: str) -> str:
    if not (text or "").strip():
        return text
    if len(text) > _MM_MAX:
        parts = _split_chunks(text, max(80, _MM_MAX - 30))
        if len(parts) <= 1 and len(text) > _MM_MAX:
            step = _MM_MAX - 10
            parts = [text[i : i + step] for i in range(0, len(text), step)]
        return "".join(
            _mymemory_translate_chunk(p, sl=sl, tl=tl) for p in parts if p is not None
        )
    langpair = f"{sl}|{tl}" if sl != "autodetect" else f"autodetect|{tl}"
    url = (
        "https://api.mymemory.translated.net/get"
        f"?q={quote(text)}&langpair={quote(langpair)}"
    )
    email = (os.environ.get("MYMEMORY_EMAIL") or "").strip()
    if email:
        url += f"&de={quote(email)}"
    last_err: Exception | None = None
    data: Any = None
    for attempt in range(4):
        try:
            with _MM_LOCK:
                global _mm_last_at
                wait = _MM_MIN_INTERVAL - (time.monotonic() - _mm_last_at)
                if wait > 0:
                    time.sleep(wait)
                data = _http_get_json(url, timeout=12.0)
                _mm_last_at = time.monotonic()
            break
        except Exception as e:
            last_err = e
            msg = str(e)
            if "429" in msg or "Too Many" in msg:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise
    else:
        raise last_err or RuntimeError("mymemory failed")
    if not isinstance(data, dict):
        raise RuntimeError("mymemory bad response")
    translated = ((data.get("responseData") or {}).get("translatedText") or "").strip()
    if not translated:
        raise RuntimeError("mymemory empty")
    up = translated.upper()
    if translated.lower().startswith("query length limit") or "MYMEMORY WARNING" in up:
        if len(text) > 200:
            mid = len(text) // 2
            return _mymemory_translate_chunk(text[:mid], sl=sl, tl=tl) + _mymemory_translate_chunk(
                text[mid:], sl=sl, tl=tl
            )
        raise RuntimeError(translated[:120])
    return translated


def _map_lang_ts(code: str, *, for_bing: bool = False) -> str:
    c = (code or "").lower()
    if c in ("zh", "zh-cn", "zh_cn", "cn", "zh-hans"):
        return "zh-Hans" if for_bing else "zh"
    if c.startswith("en"):
        return "en"
    if c in ("auto", "mixed", ""):
        return "auto"
    return c


def _translators_translate_chunk(text: str, *, sl: str, tl: str) -> str:
    """国内可达的网页机翻（bing/alibaba/sogou），经 translators 库。"""
    if not (text or "").strip():
        return text
    os.environ.setdefault("translators_default_region", "CN")
    try:
        import translators as ts  # type: ignore
    except ImportError as e:
        raise RuntimeError("translators not installed") from e

    engines = [
        x.strip()
        for x in (os.environ.get("WIKI_MT_TS_ENGINES") or "bing,alibaba,sogou").split(",")
        if x.strip()
    ]
    last_err: Exception | None = None
    for eng in engines:
        try:
            # bing 用 zh-Hans；不可传 from_language=None
            to_lang = _map_lang_ts(tl, for_bing=(eng == "bing"))
            if eng == "sogou" and to_lang.startswith("zh"):
                to_lang = "zh-CHS"
            from_lang = _map_lang_ts(sl, for_bing=(eng == "bing"))
            if from_lang in ("", "auto"):
                # 目标中文则默认源英文（wiki README 主场景）
                from_lang = "en" if str(to_lang).startswith("zh") else "zh"
            kwargs = {
                "translator": eng,
                "from_language": from_lang,
                "to_language": to_lang,
            }
            with _TS_LOCK:
                global _ts_last_at
                wait = _TS_MIN_INTERVAL - (time.monotonic() - _ts_last_at)
                if wait > 0:
                    time.sleep(wait)
                out = ts.translate_text(text, **kwargs)
                _ts_last_at = time.monotonic()
            if out and str(out).strip():
                return str(out).strip()
        except Exception as e:
            last_err = e
            logger.warning("translators/%s failed: %s", eng, e)
            continue
    raise last_err or RuntimeError("translators empty")


def _engine_pref() -> str:
    # auto（默认）| translators | mymemory | google
    return (os.environ.get("WIKI_MT_ENGINE") or "auto").strip().lower()


def _chunk_cache_path(source: str, target: str, text: str) -> Path:
    h = hashlib.sha256(
        f"{_CACHE_VER}|{source}|{target}|{text}".encode("utf-8", errors="ignore")
    ).hexdigest()[:32]
    d = _cache_dir() / "chunks"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{h}.txt"


def _mem_cache_key(source: str, target: str, text: str) -> str:
    return hashlib.sha256(
        f"{_CACHE_VER}|{source}|{target}|{text}".encode("utf-8", errors="ignore")
    ).hexdigest()[:40]


def _cache_get(source: str, target: str, text: str) -> Optional[str]:
    key = _mem_cache_key(source, target, text)
    with _mem_lock:
        hit = _mem_cache.get(key)
        if hit is not None:
            # 简单 LRU：挪到末尾
            _mem_cache.pop(key, None)
            _mem_cache[key] = hit
            return hit
    cache_p = _chunk_cache_path(source, target, text)
    try:
        if cache_p.is_file():
            cached = cache_p.read_text(encoding="utf-8")
            if cached.strip():
                _cache_put(source, target, text, cached)
                return cached
    except OSError:
        pass
    return None


def _cache_put(source: str, target: str, text: str, value: str) -> None:
    if not (value or "").strip():
        return
    key = _mem_cache_key(source, target, text)
    with _mem_lock:
        _mem_cache.pop(key, None)
        _mem_cache[key] = value
        while len(_mem_cache) > _MEM_CACHE_MAX:
            _mem_cache.pop(next(iter(_mem_cache)), None)
    try:
        _chunk_cache_path(source, target, text).write_text(value, encoding="utf-8")
    except OSError:
        pass


def _translate_chunk(text: str, *, source: str, target: str) -> str:
    if not (text or "").strip():
        return text
    if re.fullmatch(r"(?:\s|ZHOLD\d+Z)+", text or "", flags=re.I):
        return text

    cache_hit = _cache_get(source, target, text)
    if cache_hit is not None:
        return cache_hit

    eng = _engine_pref()
    g_sl = "auto" if source in ("", "auto", "mixed") else _map_lang_google(source)
    g_tl = _map_lang_google(target)
    mm_sl = _map_lang_mm(source if source not in ("mixed",) else "auto")
    mm_tl = _map_lang_mm(target)
    ts_sl = _map_lang_ts(source if source not in ("mixed",) else "auto")
    ts_tl = _map_lang_ts(target)

    def try_ts() -> str:
        return _translators_translate_chunk(text, sl=ts_sl, tl=ts_tl)

    def try_mm() -> str:
        return _mymemory_translate_chunk(text, sl=mm_sl, tl=mm_tl)

    def try_google() -> str:
        return _google_translate_chunk(text, sl=g_sl, tl=g_tl, timeout=2.5)

    order: List[str]
    if eng == "google":
        order = ["google", "ts", "mm"]
    elif eng == "translators":
        order = ["ts", "mm", "google"]
    else:
        # auto / mymemory：国内优先 bing/alibaba（MyMemory 易 429）
        order = ["ts", "mm", "google"]

    out = text
    for name in order:
        try:
            if name == "ts":
                out = try_ts()
            elif name == "mm":
                out = try_mm()
            else:
                out = try_google()
            if out and out.strip():
                break
        except Exception as e:
            logger.warning("mt %s failed: %s", name, e)
            out = text

    if out and out.strip() and out != text:
        _cache_put(source, target, text, out)
    return out


def _translate_plain_mt(text: str, *, source: str, target: str) -> str:
    chunks = _split_chunks(text, _CHUNK_CHARS)
    if not chunks:
        return text
    results: List[Optional[str]] = [None] * len(chunks)

    def one(i: int, chunk: str) -> Tuple[int, str]:
        return i, _translate_chunk(chunk, source=source, target=target)

    workers = min(_MAX_WORKERS, max(1, len(chunks)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(one, i, c) for i, c in enumerate(chunks)]
        for fut in as_completed(futs):
            i, tr = fut.result()
            results[i] = tr
    return "".join(x if x is not None else "" for x in results)


def _protect_markdown_structure(text: str) -> Tuple[str, List[str]]:
    """抽出代码块/表格/HTML/徽章 + 行前缀 + 行内标记。"""
    held: List[str] = []

    def hold(m: re.Match) -> str:
        held.append(m.group(0))
        return _HOLD_FMT.format(len(held) - 1)

    def hold_text(block: str) -> str:
        held.append(block)
        return _HOLD_FMT.format(len(held) - 1)

    def merge_inline(rest: str) -> str:
        prot, more = _protect_inline(rest, start=len(held))
        held.extend(more)
        return prot

    s = text or ""
    s = re.sub(r"```[\s\S]*?```", hold, s)
    # LaTeX 公式整段冻结，避免机翻拆坏
    s = re.sub(r"\$\$[\s\S]+?\$\$", hold, s)
    s = re.sub(r"(?<!\$)\$(?!\$)((?:\\.|[^$\n\\])+)\$", hold, s)
    s = re.sub(r"\\\[[\s\S]*?\\\]", hold, s)
    s = re.sub(r"\\\([\s\S]*?\\\)", hold, s)
    # 仅冻结多媒体；div/p/table 只冻标签，正文仍可译
    s = re.sub(
        r"<(video|details|picture)\b[\s\S]*?</\1\s*>",
        hold,
        s,
        flags=re.I,
    )
    s = re.sub(r"</?[a-zA-Z][^>\n]*>", hold, s)

    raw_lines = s.split("\n")
    lines_out: List[str] = []
    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]

        if re.fullmatch(r"\s*ZHOLD\d+Z\s*", line or "", flags=re.I):
            lines_out.append(line)
            i += 1
            continue
        if re.fullmatch(r"[\s\-*_=]+", line or ""):
            lines_out.append(line)
            i += 1
            continue

        # Markdown 表格：按单元格保护后送译（分隔行整行冻结）
        if "|" in line and line.strip().startswith("|"):
            block_lines: List[str] = []
            j = i
            while j < len(raw_lines) and "|" in raw_lines[j]:
                row = raw_lines[j]
                if re.search(r"\|\s*:?-{3,}:?\s*\|", row):
                    block_lines.append(hold_text(row))
                else:
                    cells = row.split("|")
                    out_cells: List[str] = []
                    for cell in cells:
                        raw_c = cell
                        c = cell.strip()
                        if not c:
                            out_cells.append(raw_c)
                            continue
                        if re.fullmatch(r":?-{3,}:?", c):
                            out_cells.append(raw_c)
                            continue
                        out_cells.append(merge_inline(c))
                    block_lines.append("|".join(out_cells))
                j += 1
            lines_out.extend(block_lines)
            i = j
            continue

        # 徽章 / 纯图片行整行冻结
        if re.match(r"^\s*(?:\[!\[|!\[)", line):
            lines_out.append(hold_text(line))
            i += 1
            continue

        m = re.match(r"^(#{1,6}\s+)(.*)$", line)
        if m:
            held.append(m.group(1))
            lines_out.append(_HOLD_FMT.format(len(held) - 1) + merge_inline(m.group(2)))
            i += 1
            continue

        m = re.match(r"^(\s*(?:[-*+]|\d+\.)\s+)(.*)$", line)
        if m:
            held.append(m.group(1))
            lines_out.append(_HOLD_FMT.format(len(held) - 1) + merge_inline(m.group(2)))
            i += 1
            continue

        m = re.match(r"^(>\s?)(.*)$", line)
        if m:
            held.append(m.group(1))
            lines_out.append(_HOLD_FMT.format(len(held) - 1) + merge_inline(m.group(2)))
            i += 1
            continue

        lines_out.append(merge_inline(line))
        i += 1

    return "\n".join(lines_out), held


def _translate_markdown_mt(text: str, *, source: str, target: str) -> str:
    """按行保护结构；跳过已是目标语的行；打包机翻后按 [[n]] 拆回。"""
    if not (text or "").strip():
        return text

    protected, held = _protect_markdown_structure(text)
    lines = protected.split("\n")
    indexed: List[Tuple[int, str]] = []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        if re.fullmatch(r"\s*ZHOLD\d+Z\s*", line, flags=re.I):
            continue
        if _line_already_target(line, target):
            continue
        indexed.append((i, line))

    if not indexed:
        return _repair_markdown_artifacts(_restore_held(protected, held))

    # 多行打包（[[n]] 分隔），减少请求次数；解析失败则保留原文
    packed_chunks: List[str] = []
    chunk_ids: List[List[int]] = []
    buf_parts: List[str] = []
    buf_ids: List[int] = []
    buf_len = 0
    for i, line in indexed:
        piece = f"[[{i}]] {line}"
        if buf_parts and buf_len + len(piece) + 1 > _CHUNK_CHARS:
            packed_chunks.append("\n".join(buf_parts))
            chunk_ids.append(buf_ids)
            buf_parts, buf_ids, buf_len = [], [], 0
        buf_parts.append(piece)
        buf_ids.append(i)
        buf_len += len(piece) + 1
    if buf_parts:
        packed_chunks.append("\n".join(buf_parts))
        chunk_ids.append(buf_ids)

    translated_map: Dict[int, str] = {}
    results: List[Optional[str]] = [None] * len(packed_chunks)

    def one(ci: int, chunk: str) -> Tuple[int, str]:
        return ci, _translate_chunk(chunk, source=source, target=target)

    workers = min(_MAX_WORKERS, max(1, len(packed_chunks)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(one, i, c) for i, c in enumerate(packed_chunks)]
        for fut in as_completed(futs):
            ci, tr = fut.result()
            results[ci] = tr

    mark_re = re.compile(r"\[\[(\d+)\]\]\s*")
    for ci, tr in enumerate(results):
        if not tr:
            continue
        parts = mark_re.split(tr)
        parsed = False
        if len(parts) >= 3:
            it = iter(parts[1:])
            for id_s, body in zip(it, it):
                try:
                    translated_map[int(id_s)] = (body or "").strip()
                    parsed = True
                except ValueError:
                    continue
        if not parsed and len(chunk_ids[ci]) == 1:
            # 单行块：去掉可能残留的 [[n]]
            only = chunk_ids[ci][0]
            body = mark_re.sub("", tr).strip()
            if body:
                translated_map[only] = body

    out_lines: List[str] = []
    for i, line in enumerate(lines):
        if not line.strip():
            out_lines.append(line)
            continue
        out_lines.append(translated_map.get(i, line))

    restored = _restore_held("\n".join(out_lines), held)
    return _repair_markdown_artifacts(restored)


def _mostly_untranslated(src: str, out: str, target: str) -> bool:
    """译文几乎没改写源语言正文时视为失败（常见于限流回退原文）。"""
    if target != "zh":
        return False
    # 统计「整行偏英文」在译后是否仍偏英文
    def eng_lines(text: str) -> int:
        n = 0
        for ln in (text or "").splitlines():
            plain = re.sub(r"`[^`]+`|https?://\S+|!\[[^\]]*\]\([^)]+\)|\[[^\]]*\]\([^)]+\)", "", ln)
            plain = re.sub(r"<[^>]+>", "", plain)
            cjk = len(_CJK_RE.findall(plain))
            latin = len(re.findall(r"[A-Za-z]", plain))
            if latin >= 40 and cjk < 8:
                n += 1
        return n

    src_eng = eng_lines(src)
    out_eng = eng_lines(out)
    if src_eng >= 3 and out_eng >= max(2, int(src_eng * 0.7)):
        return True
    src_latin = len(re.findall(r"[A-Za-z]", src or ""))
    out_cjk = len(_CJK_RE.findall(out or ""))
    out_latin = len(re.findall(r"[A-Za-z]", out or ""))
    if src_latin < 80:
        return False
    if out_cjk < 40 and out_latin > out_cjk * 3:
        return True
    return False


def _translate_text_mt(text: str, *, source: str, target: str) -> str:
    """标题等短文本：浅保护后机翻。"""
    prot, held = _protect_inline_shallow(text)
    tr = _translate_plain_mt(prot, source=source, target=target)
    return _repair_markdown_artifacts(_restore_held(tr, held))


def translate_wiki_content(
    *,
    title: str,
    markdown: str,
    target: str,
    path: str = "",
    use_cache: bool = True,
) -> Dict[str, Any]:
    """将标题+正文译为 zh 或 en（机器翻译，全文不截断）。"""
    tgt = (target or "").strip().lower()
    if tgt in ("zh-cn", "zh_cn", "cn", "chinese", "中文"):
        tgt = "zh"
    elif tgt in ("en-us", "en_us", "english", "英文"):
        tgt = "en"
    if tgt not in ("zh", "en"):
        return {"ok": False, "error": "target 须为 zh 或 en"}

    title = (title or "").strip()
    markdown = markdown or ""
    if not markdown.strip() and not title:
        return {"ok": False, "error": "无可翻译内容"}

    src_lang = detect_primary_lang(title + "\n" + markdown)
    if src_lang == tgt:
        return {
            "ok": True,
            "target": tgt,
            "source_lang": src_lang,
            "skipped": "already_target_lang",
            "title": title,
            "markdown": markdown,
            "cached": False,
            "engine": "none",
            "truncated": False,
        }

    fm, body = _split_front_body(markdown)
    if not body.strip():
        body = markdown
        fm = ""

    key = _cache_key(path, tgt, title, body)
    cache_file = _cache_dir() / f"{key}.json"
    if use_cache and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            c_title = str(cached.get("title") or "").strip()
            c_body = str(cached.get("body") or "").strip()
            # 拒绝坏缓存：拆散粗体 / 粘连标题 / 几乎未译
            bad = bool(
                c_body
                and (
                    "* *" in c_body
                    or re.search(r"[^\n#]#{2,6}\s", c_body)
                    or _mostly_untranslated(body, c_body, tgt)
                )
            )
            if bad:
                cache_file.unlink(missing_ok=True)
            elif c_body:
                return {
                    "ok": True,
                    "target": tgt,
                    "source_lang": src_lang,
                    "title": c_title or title,
                    "markdown": fm + c_body,
                    "cached": True,
                    "engine": "cache",
                    "truncated": False,
                }
            else:
                cache_file.unlink(missing_ok=True)
        except Exception:
            pass

    engine = _engine_pref()
    try:
        out_title = title
        out_body = body
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_title = (
                pool.submit(_translate_text_mt, title, source=src_lang, target=tgt)
                if title
                else None
            )
            f_body = (
                pool.submit(_translate_markdown_mt, body, source=src_lang, target=tgt)
                if body
                else None
            )
            if f_title is not None:
                out_title = f_title.result()
            if f_body is not None:
                out_body = f_body.result()
    except Exception as e:
        logger.exception("mt translate failed")
        return {"ok": False, "error": f"机器翻译失败: {e}"}

    out_title = (out_title or "").strip() or title
    out_body = (out_body or "").strip()
    if not out_body and body.strip():
        return {"ok": False, "error": "译文正文为空，请重试"}

    partial = _mostly_untranslated(body, out_body, tgt)
    if not partial:
        try:
            cache_file.write_text(
                json.dumps(
                    {"title": out_title, "body": out_body, "engine": engine},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass
    else:
        logger.warning("mt result looks untranslated for %s → %s", path or title, tgt)

    return {
        "ok": True,
        "target": tgt,
        "source_lang": src_lang,
        "title": out_title,
        "markdown": fm + out_body,
        "cached": False,
        "engine": engine,
        "truncated": False,
        "partial": partial,
    }


def translate_text_batch(
    texts: List[str],
    *,
    target: str,
    source: str = "auto",
) -> Dict[str, Any]:
    """浏览器式：批量翻译纯文本片段；短句打包少请求，并行加速。"""
    tgt = (target or "").strip().lower()
    if tgt in ("zh-cn", "zh_cn", "cn", "chinese", "中文"):
        tgt = "zh"
    elif tgt in ("en-us", "en_us", "english", "英文"):
        tgt = "en"
    if tgt not in ("zh", "en"):
        return {"ok": False, "error": "target 须为 zh 或 en"}

    items = [str(t) if t is not None else "" for t in (texts or [])]
    if not items:
        return {"ok": True, "target": tgt, "texts": [], "engine": _engine_pref()}

    src = (source or "auto").strip().lower() or "auto"
    if src == "auto":
        src = "en" if tgt == "zh" else "zh"

    # 去重
    uniq: List[str] = []
    index_of: Dict[str, int] = {}
    for t in items:
        if t not in index_of:
            index_of[t] = len(uniq)
            uniq.append(t)

    translated_uniq: List[Optional[str]] = [None] * len(uniq)
    need_idx: List[int] = []
    for i, s in enumerate(uniq):
        if not (s or "").strip() or not re.search(r"[A-Za-z\u4e00-\u9fff]", s):
            translated_uniq[i] = s
            continue
        if tgt == "zh" and _line_already_target(s, "zh"):
            translated_uniq[i] = s
            continue
        if tgt == "en" and _line_already_target(s, "en"):
            translated_uniq[i] = s
            continue
        # 命中内存/磁盘缓存则跳过联网
        cached = _cache_get(src, tgt, s)
        if cached is not None:
            translated_uniq[i] = cached
            continue
        need_idx.append(i)

    def translate_one(s: str) -> str:
        if len(s) > max(_MM_MAX, _PACK_CHARS):
            parts = _split_chunks(s, _CHUNK_CHARS)
            return "".join(
                _translate_chunk(p, source=src, target=tgt) for p in parts if p
            )
        return _translate_chunk(s, source=src, target=tgt)

    # 短句打包成大块，一次机翻多句
    packs: List[List[int]] = []
    buf: List[int] = []
    buf_len = 0
    for i in need_idx:
        s = uniq[i]
        # 很长单独译，避免拆包失败
        if len(s) > 400:
            if buf:
                packs.append(buf)
                buf, buf_len = [], 0
            packs.append([i])
            continue
        piece_len = len(s) + 12
        if buf and buf_len + piece_len > _PACK_CHARS:
            packs.append(buf)
            buf, buf_len = [], 0
        buf.append(i)
        buf_len += piece_len
    if buf:
        packs.append(buf)

    mark_re = re.compile(r"\[\[(\d+)\]\]\s*")

    def run_pack(pack: List[int]) -> Dict[int, str]:
        out_map: Dict[int, str] = {}
        if len(pack) == 1:
            i = pack[0]
            out_map[i] = translate_one(uniq[i])
            return out_map
        # 用稳定序号打包（包内 0..n-1），避免与全文下标混淆
        blob = "\n".join(f"[[{j}]] {uniq[pack[j]]}" for j in range(len(pack)))
        tr = _translate_chunk(blob, source=src, target=tgt)
        parts = mark_re.split(tr or "")
        parsed = 0
        if len(parts) >= 3:
            it = iter(parts[1:])
            for id_s, body in zip(it, it):
                try:
                    j = int(id_s)
                except ValueError:
                    continue
                if 0 <= j < len(pack):
                    out_map[pack[j]] = (body or "").strip() or uniq[pack[j]]
                    parsed += 1
        # 解析不足则逐条回退
        if parsed < len(pack):
            for i in pack:
                if i not in out_map:
                    out_map[i] = translate_one(uniq[i])
        return out_map

    workers = min(max(1, _MAX_WORKERS), max(1, len(packs)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(run_pack, p) for p in packs]
        for fut in as_completed(futs):
            try:
                mp = fut.result()
            except Exception as e:
                logger.warning("pack translate failed: %s", e)
                continue
            for i, tr in mp.items():
                translated_uniq[i] = tr

    for i, s in enumerate(uniq):
        if translated_uniq[i] is None:
            translated_uniq[i] = s

    out = [translated_uniq[index_of[t]] or t for t in items]
    return {
        "ok": True,
        "target": tgt,
        "texts": out,
        "engine": _engine_pref(),
        "unique": len(uniq),
        "total": len(items),
        "packed": len(packs),
        "workers": workers,
    }
