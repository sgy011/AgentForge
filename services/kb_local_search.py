# -*- coding: utf-8 -*-
"""
企业级本地知识库检索：

1. 分块：按 Markdown 标题 / 段落切块
2. 命中摘录：取关键词附近窗口，而非文件头
3. 去重加权：wiki 优先于 raw；同 URL/同正文指纹去重；标题/H2/标签加权
4. 混合检索：BM25-like 词面分 + 结构分 + 时效分（RRF 融合）
5. 可选向量通道：若本地 Chroma 已有集合则参与融合，失败则静默降级
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_META_SKIP = frozenset(
    {"index.md", "log.md", "lint-report.md", "ingest_log.md", "00_index.md"}
)

# 领域同义扩展（中英混检）
_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "llm": ("大模型", "语言模型", "large language model"),
    "大模型": ("llm", "gpt", "语言模型"),
    "tokenizer": ("分词", "tokenizers", "encode", "decode"),
    "分词": ("tokenizer", "tokenizers"),
    "agent": ("智能体", "agents"),
    "智能体": ("agent", "agents"),
    "框架": ("framework", "frameworks", "agent framework"),
    "framework": ("框架",),
    "rag": ("检索增强", "retrieval"),
    "embedding": ("嵌入", "向量"),
    "嵌入": ("embedding", "向量"),
    "multimodal": ("多模态",),
    "多模态": ("multimodal",),
    "deepmind": ("谷歌deepmind", "google deepmind"),
    "gemini": ("双子座",),
    "arxiv": ("论文", "preprint"),
    "论文": ("paper", "arxiv"),
}

# 优先整词匹配的领域词（长词在前，避免「智能体」被拆成「智能/能体」后同义扩展失效）
_CJK_LEXICON: Tuple[str, ...] = tuple(
    sorted(
        {
            "多智能体系统",
            "多智能体",
            "智能体框架",
            "智能体",
            "大语言模型",
            "大模型",
            "语言模型",
            "检索增强",
            "向量数据库",
            "知识库",
            "微调",
            "预训练",
            "框架",
            "架构",
            "白皮书",
        },
        key=len,
        reverse=True,
    )
)

# 虚词/疑问词：出现在双字任一侧则丢弃该 bigram，减少「体的/的框/有哪」噪声
_CJK_STOP_CHARS = set("的了吗呢吧啊么着过和与及在有哪是什些呀嘛呗就还很")

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+)$", re.M)

# 进程内索引缓存
_INDEX_CACHE: Dict[str, Any] = {"built_at": 0.0, "sig": "", "chunks": []}
_INDEX_TTL = float(os.getenv("AGENT_KB_INDEX_TTL", "120"))


@dataclass
class Chunk:
    chunk_id: str
    path: Path
    rel: str
    title: str
    heading: str
    text: str
    tags: List[str] = field(default_factory=list)
    url: str = ""
    source_id: str = ""
    kind: str = ""
    published: str = ""
    ingested_at: str = ""
    mtime: float = 0.0
    is_wiki: bool = False
    content_hash: str = ""
    tokens: List[str] = field(default_factory=list)
    depth: str = ""
    searchable: bool = True
    age_days: float = 0.0


def _kb_policy() -> Dict[str, Any]:
    try:
        from config import (
            KB_EXCLUDE_THIN,
            KB_STALE_DAYS,
            KB_MIN_SCORE_RATIO,
            KB_INDEX_TTL,
        )

        return {
            "exclude_thin": bool(KB_EXCLUDE_THIN),
            "stale_days": int(KB_STALE_DAYS),
            "min_score_ratio": float(KB_MIN_SCORE_RATIO),
            "index_ttl": float(KB_INDEX_TTL),
        }
    except Exception:
        return {
            "exclude_thin": True,
            "stale_days": 90,
            "min_score_ratio": 0.55,
            "index_ttl": 120.0,
        }


def _kb_roots() -> List[Path]:
    roots: List[Path] = []
    try:
        from config import KB_DOCS_DIR, ROOT

        roots.append(Path(KB_DOCS_DIR) / "wiki")
        roots.append(Path(KB_DOCS_DIR) / "raw")
        # 不把 KB_DOCS_DIR 根目录整体扫入，避免 wiki/raw 被重复索引
    except Exception:
        here = Path(__file__).resolve().parent.parent
        roots.extend(
            [
                here / "workspace" / "zsk" / "wiki",
                here / "workspace" / "zsk" / "raw",
            ]
        )
    out: List[Path] = []
    seen = set()
    for r in roots:
        try:
            key = str(r.resolve())
        except OSError:
            key = str(r)
        if key in seen:
            continue
        seen.add(key)
        if r.is_dir():
            out.append(r)
    return out


def _rel_path(path: Path) -> str:
    try:
        from config import ROOT

        return str(path.relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(path).replace("\\", "/")


def _parse_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    meta: Dict[str, Any] = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
        if key == "tags":
            # [a, b] 或 a, b
            val = val.strip("[]")
            meta[key] = [t.strip() for t in re.split(r"[,，]", val) if t.strip()]
        else:
            meta[key] = val
    body = text[m.end() :]
    return meta, body


def _is_noise_bigram(bi: str) -> bool:
    if len(bi) != 2:
        return False
    return bi[0] in _CJK_STOP_CHARS or bi[1] in _CJK_STOP_CHARS


def _tokenize(text: str) -> List[str]:
    """中英混合分词：英文词 + 领域整词 + 过滤虚词后的 CJK 双字；单字仅在无双字时保留。"""
    t = (text or "").strip().lower()
    if not t:
        return []
    toks: List[str] = []
    for w in re.findall(r"[a-zA-Z0-9_]{2,}", t):
        if w not in toks:
            toks.append(w)
    cjk = "".join(ch for ch in t if "\u4e00" <= ch <= "\u9fff")
    if not cjk:
        return toks

    covered = [False] * len(cjk)
    i = 0
    while i < len(cjk):
        matched = ""
        for term in _CJK_LEXICON:
            if cjk.startswith(term, i):
                matched = term
                break
        if matched:
            if matched not in toks:
                toks.append(matched)
            for j in range(i, i + len(matched)):
                covered[j] = True
            i += len(matched)
        else:
            i += 1

    bigrams: List[str] = []
    for i in range(len(cjk) - 1):
        # 已被领域整词覆盖的跨度不再拆 bigram，避免「智能体」再拆「智能/能体」冲淡 IDF
        if covered[i] and covered[i + 1]:
            continue
        bi = cjk[i : i + 2]
        if _is_noise_bigram(bi):
            continue
        if bi not in toks:
            toks.append(bi)
        if bi not in bigrams:
            bigrams.append(bi)

    # 无双字可抽时（单字查询）才保留单字，否则单字 IDF 过弱会淹没检索
    if cjk and not bigrams and not any(len(x) >= 2 and all("\u4e00" <= ch <= "\u9fff" for ch in x) for x in toks):
        for ch in cjk:
            if ch not in toks:
                toks.append(ch)
    return toks


def _expand_query_tokens(query: str) -> List[str]:
    base = _tokenize(query)
    out: List[str] = []
    seen = set()
    for t in base:
        if t not in seen:
            seen.add(t)
            out.append(t)
        for syn in _SYNONYMS.get(t, ()):
            s = syn.lower()
            if s not in seen:
                seen.add(s)
                out.append(s)
            for piece in _tokenize(syn):
                if piece not in seen:
                    seen.add(piece)
                    out.append(piece)
    return out[:60]


def _is_concept_query(q: str) -> bool:
    q = q or ""
    keys = (
        "有哪些",
        "是什么",
        "什么是",
        "怎么",
        "如何",
        "原理",
        "区别",
        "对比",
        "框架",
        "清单",
        "介绍",
        "简述",
        "讲解",
    )
    return any(k in q for k in keys)


def _is_newsish_chunk(ch: "Chunk") -> bool:
    rel = (ch.rel or "").replace("\\", "/").lower()
    title = (ch.title or "").lower()
    if "ai_news_daily" in rel or "/04_industry/" in rel:
        return True
    if "日报" in title or "news" in rel:
        return True
    return False


def _split_chunks(body: str, *, max_chars: int = 900, overlap: int = 80) -> List[Tuple[str, str]]:
    """返回 (heading, chunk_text)。按标题切，过长再按段落切。"""
    body = (body or "").strip()
    if not body:
        return []

    sections: List[Tuple[str, str]] = []
    matches = list(_HEADING_RE.finditer(body))
    if not matches:
        sections.append(("", body))
    else:
        # 序言
        if matches[0].start() > 0:
            pref = body[: matches[0].start()].strip()
            if pref:
                sections.append(("", pref))
        for i, m in enumerate(matches):
            heading = m.group(2).strip()
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
            content = body[start:end].strip()
            sections.append((heading, f"{m.group(0).strip()}\n{content}".strip()))

    out: List[Tuple[str, str]] = []
    for heading, sec in sections:
        if len(sec) <= max_chars:
            if sec.strip():
                out.append((heading, sec.strip()))
            continue
        paras = re.split(r"\n\s*\n", sec)
        buf = ""
        for p in paras:
            p = p.strip()
            if not p:
                continue
            if not buf:
                buf = p
            elif len(buf) + len(p) + 2 <= max_chars:
                buf = buf + "\n\n" + p
            else:
                out.append((heading, buf))
                # overlap
                tail = buf[-overlap:] if overlap and len(buf) > overlap else ""
                buf = (tail + "\n\n" + p).strip() if tail else p
        if buf.strip():
            out.append((heading, buf.strip()))
    return out


def _extract_legacy_meta(text: str) -> Dict[str, str]:
    """兼容旧入库格式（加粗字段）。"""
    meta: Dict[str, str] = {}
    m = re.search(r"\*\*来源\*\*[：:]\s*\[([^\]]+)\]\(([^)]+)\)", text)
    if m:
        meta["source_name"] = m.group(1).strip()
        meta["url"] = m.group(2).strip()
    m = re.search(r"\*\*信源 ID\*\*[：:]\s*`?([^`\n]+)`?", text)
    if m:
        meta["source_id"] = m.group(1).strip()
    m = re.search(r"\*\*摄入日期\*\*[：:]\s*([^\n]+)", text)
    if m:
        meta["ingested_at"] = m.group(1).strip()
    m = re.search(r"\*\*发布信息\*\*[：:]\s*([^\n]+)", text)
    if m:
        meta["published"] = m.group(1).strip()
    m = re.search(r"^##\s*标签\s*\n([^\n#]+)", text, re.M)
    if m:
        meta["tags"] = m.group(1).strip()
    return meta


def _content_fingerprint(title: str, url: str, body: str) -> str:
    raw = f"{(url or '').strip().lower()}|{(title or '').strip().lower()}|{body[:800]}".encode(
        "utf-8", errors="ignore"
    )
    return hashlib.sha1(raw).hexdigest()[:16]


def _iter_md_files(root: Path) -> List[Path]:
    files: List[Path] = []
    for p in root.rglob("*.md"):
        if not p.is_file():
            continue
        if p.name.startswith(".") or p.name in _META_SKIP:
            continue
        # 跳过日志目录
        if "logs" in p.parts:
            continue
        files.append(p)
    return files


def _corpus_signature(roots: List[Path]) -> str:
    parts: List[str] = []
    for root in roots:
        for p in _iter_md_files(root):
            try:
                st = p.stat()
                parts.append(f"{p}:{int(st.st_mtime)}:{st.st_size}")
            except OSError:
                continue
    parts.sort()
    return hashlib.sha1("|".join(parts).encode("utf-8", errors="ignore")).hexdigest()[:24]


def build_chunk_index(*, force: bool = False) -> List[Chunk]:
    now = time.time()
    policy = _kb_policy()
    global _INDEX_TTL
    _INDEX_TTL = float(policy.get("index_ttl") or 120)
    roots = _kb_roots()
    sig = _corpus_signature(roots) + f"|thin={policy['exclude_thin']}|stale={policy['stale_days']}"
    if (
        not force
        and _INDEX_CACHE.get("chunks")
        and _INDEX_CACHE.get("sig") == sig
        and now - float(_INDEX_CACHE.get("built_at") or 0) < _INDEX_TTL
    ):
        return list(_INDEX_CACHE["chunks"])

    chunks: List[Chunk] = []
    skipped_thin = 0
    for root in roots:
        for path in _iter_md_files(root):
            try:
                raw = path.read_text(encoding="utf-8", errors="ignore")
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if not raw.strip():
                continue
            fm, body = _parse_frontmatter(raw)
            legacy = _extract_legacy_meta(raw) if not fm else {}
            title = (fm.get("title") or "").strip()
            if not title:
                hm = re.search(r"^#\s+(.+)$", body or raw, re.M)
                title = hm.group(1).strip() if hm else path.stem
            url = (fm.get("url") or legacy.get("url") or "").strip()
            source_id = (fm.get("source_id") or legacy.get("source_id") or "").strip()
            kind = (fm.get("kind") or "").strip()
            published = (fm.get("published") or legacy.get("published") or "").strip()
            ingested_at = (fm.get("ingested_at") or legacy.get("ingested_at") or "").strip()
            depth = (fm.get("depth") or "").strip().lower()
            tags = fm.get("tags") if isinstance(fm.get("tags"), list) else []
            if not tags and legacy.get("tags"):
                tags = [t.strip() for t in re.split(r"[,，]", legacy["tags"]) if t.strip()]

            # 摘要长度辅助判断 thin
            abs_m = re.search(r"##\s*核心摘要\s*\n([\s\S]*?)(?=\n## |\Z)", body or "")
            abstract = (abs_m.group(1) if abs_m else "").strip()
            has_condense = "## 浓缩要点（自动）" in (body or raw)
            if not depth:
                if has_condense or len(abstract) >= 800:
                    depth = "condensed" if has_condense else "full_abstract"
                elif len(abstract) >= 200:
                    depth = "summary"
                else:
                    depth = "thin"

            # thin 不参与检索（文件仍保留在磁盘，可后续浓缩）
            if policy["exclude_thin"] and depth == "thin" and not has_condense:
                skipped_thin += 1
                continue

            rel = _rel_path(path)
            parts_l = {p.lower() for p in path.parts}
            is_raw = "raw" in parts_l
            is_wiki = ("wiki" in parts_l) and not is_raw
            age_days = max(0.0, (now - mtime) / 86400.0)
            if ingested_at:
                try:
                    from datetime import datetime as _dt

                    age_days = max(
                        age_days,
                        (now - _dt.strptime(ingested_at[:10], "%Y-%m-%d").timestamp()) / 86400.0,
                    )
                except Exception:
                    pass

            parts = _split_chunks(body or raw)
            if not parts:
                parts = [("", (body or raw)[:1200])]

            for i, (heading, ctext) in enumerate(parts):
                fp = _content_fingerprint(title, url, ctext)
                toks = _tokenize(f"{title}\n{heading}\n{' '.join(tags)}\n{ctext}")
                chunks.append(
                    Chunk(
                        chunk_id=f"{path.stem}#c{i}",
                        path=path,
                        rel=rel,
                        title=title[:160],
                        heading=(heading or "")[:120],
                        text=ctext,
                        tags=list(tags)[:20],
                        url=url,
                        source_id=source_id,
                        kind=kind,
                        published=published,
                        ingested_at=ingested_at,
                        mtime=mtime,
                        is_wiki=bool(is_wiki and not is_raw) or (is_wiki and "/wiki/" in rel),
                        content_hash=fp,
                        tokens=toks,
                        depth=depth,
                        searchable=True,
                        age_days=age_days,
                    )
                )

    # 入库去重：同 url+title 或同正文指纹，wiki 优先于 raw
    by_key: Dict[str, Chunk] = {}
    orphans: List[Chunk] = []
    for ch in chunks:
        key = ""
        if ch.url:
            key = f"u:{(ch.url or '').lower()}|{(ch.title or '').lower()}|{ch.chunk_id.split('#')[-1]}"
        elif ch.content_hash:
            key = f"h:{ch.content_hash}|{ch.chunk_id.split('#')[-1]}"
        if not key:
            orphans.append(ch)
            continue
        prev = by_key.get(key)
        if prev is None:
            by_key[key] = ch
        elif ch.is_wiki and not prev.is_wiki:
            by_key[key] = ch
    chunks = list(by_key.values()) + orphans

    _INDEX_CACHE["built_at"] = now
    _INDEX_CACHE["sig"] = sig
    _INDEX_CACHE["chunks"] = chunks
    _INDEX_CACHE["skipped_thin"] = skipped_thin
    logger.info(
        "KB index built: %d chunks (skipped_thin=%d) roots=%d sig=%s",
        len(chunks),
        skipped_thin,
        len(roots),
        sig,
    )
    return chunks


def _bm25_scores(chunks: List[Chunk], q_tokens: List[str]) -> Dict[int, float]:
    """经典 BM25 近似，单次检索内现算 IDF。"""
    if not chunks or not q_tokens:
        return {}
    N = len(chunks)
    df: Dict[str, int] = {}
    for t in q_tokens:
        c = 0
        for ch in chunks:
            if t in ch.tokens or t in ch.text.lower() or t in ch.title.lower():
                c += 1
        df[t] = c
    avgdl = sum(max(len(ch.tokens), 1) for ch in chunks) / max(N, 1)
    k1, b = 1.4, 0.75
    scores: Dict[int, float] = {}
    for i, ch in enumerate(chunks):
        # 轻量 tf：用 tokens 列表计数不够快时用 count
        blob = f"{ch.title}\n{ch.heading}\n{' '.join(ch.tags)}\n{ch.text}".lower()
        dl = max(len(ch.tokens), 1)
        s = 0.0
        for t in q_tokens:
            if not t:
                continue
            tf = blob.count(t)
            if tf <= 0:
                continue
            n_q = df.get(t) or 0
            idf = math.log(1 + (N - n_q + 0.5) / (n_q + 0.5))
            s += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * dl / avgdl))
        if s > 0:
            scores[i] = s
    return scores


def _structural_scores(chunks: List[Chunk], q_tokens: List[str], q_raw: str) -> Dict[int, float]:
    q_low = (q_raw or "").lower()
    concept_q = _is_concept_query(q_raw)
    # 查询里的「类型/意图」实义词：命中则强加，缺失则降权（抑制仅蹭到「智能体」的新闻）
    intent_keys = tuple(
        k for k in ("框架", "架构", "原理", "机制", "协议", "算法", "清单", "白皮书") if k in q_low
    )
    core_toks = [t for t in q_tokens if len(t) >= 2]
    policy = _kb_policy()
    stale_days = float(policy.get("stale_days") or 90)
    scores: Dict[int, float] = {}
    now = time.time()
    for i, ch in enumerate(chunks):
        s = 0.0
        title_l = ch.title.lower()
        head_l = ch.heading.lower()
        tags_l = " ".join(ch.tags).lower()
        text_head = (ch.text or "")[:500].lower()
        for t in q_tokens:
            if not t:
                continue
            if t in title_l:
                s += 4.5
            if t in head_l:
                s += 2.5
            if t in tags_l:
                s += 2.0
            if t == ch.source_id.lower() or t in (ch.kind or "").lower():
                s += 1.5
        if any(t in title_l for t in q_tokens if len(t) >= 3):
            s += 1.0
        # 标题/小标题覆盖率：实义词落得越多越相关
        if core_toks:
            cover = sum(1 for t in core_toks if t in title_l or t in head_l) / float(len(core_toks))
            s += 4.0 * cover
        for key in intent_keys:
            if key in title_l or key in head_l:
                s += 6.0
            elif key in text_head:
                s += 1.5
            else:
                s *= 0.5
        # 「智能体 + 框架」类问题：标题只有「框架」却完全不提智能体/agent 的，降权
        wants_agent = any(t in core_toks for t in ("智能体", "agent", "agents", "多智能体"))
        if wants_agent and intent_keys:
            agent_hit = any(
                x in title_l or x in head_l or x in text_head
                for x in ("智能体", "agent", "agents", "多智能体", "multi-agent", "multiagent")
            )
            if not agent_hit:
                s *= 0.35
        rel_l = (ch.rel or "").replace("\\", "/").lower()
        if concept_q and ("/02_frameworks/" in rel_l or "/build/agent/" in rel_l):
            s += 2.8
        if concept_q and ("/03_papers/" in rel_l or "/raw/papers/" in rel_l):
            s *= 0.65
        if ch.is_wiki:
            s += 1.2
        else:
            s -= 0.2
        # 时效：新文加权；超过 stale_days 强降权
        # 概念问答不过度追新，避免日报抢过专栏定义页
        age_days = ch.age_days if ch.age_days > 0 else max(0.0, (now - ch.mtime) / 86400.0)
        fresh_boost = 1.5 if age_days < 30 else (0.6 if age_days < 60 else 0.0)
        if concept_q and _is_newsish_chunk(ch):
            fresh_boost *= 0.25
        s += fresh_boost
        if age_days >= stale_days:
            s *= 0.35
        elif age_days >= stale_days * 0.5:
            s *= 0.7
        # 概念问答压低行业日报/快讯噪声
        if concept_q and _is_newsish_chunk(ch):
            s *= 0.4
        # 深度加分
        if ch.depth in ("condensed", "full_abstract", "readme"):
            s += 1.0
        elif ch.depth == "summary":
            s += 0.3
        if ch.url and ch.url in q_low:
            s += 3.0
        if s > 0:
            scores[i] = s
    return scores


def _rrf_fuse(
    rank_lists: List[List[int]],
    *,
    k: int = 60,
    weights: Optional[List[float]] = None,
) -> Dict[int, float]:
    weights = weights or [1.0] * len(rank_lists)
    fused: Dict[int, float] = {}
    for w, ranks in zip(weights, rank_lists):
        for r, idx in enumerate(ranks):
            fused[idx] = fused.get(idx, 0.0) + w * (1.0 / (k + r + 1))
    return fused


def _hit_excerpt(text: str, q_tokens: List[str], *, window: int = 520) -> str:
    """取第一个命中词附近窗口。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    if len(raw) <= window * 2:
        return raw
    low = raw.lower()
    pos = -1
    for t in sorted(q_tokens, key=len, reverse=True):
        if len(t) < 2:
            continue
        p = low.find(t.lower())
        if p >= 0:
            pos = p
            break
    if pos < 0:
        return raw[: window * 2] + ("…" if len(raw) > window * 2 else "")
    start = max(0, pos - window // 2)
    end = min(len(raw), start + window * 2)
    if end - start < window and start > 0:
        start = max(0, end - window * 2)
    snippet = raw[start:end].strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(raw):
        snippet = snippet + "…"
    return snippet


def _dedupe_chunks(chunks: List[Chunk], ranked_idx: List[int]) -> List[int]:
    """同 content_hash / 同 url+title：优先 wiki、更高分（靠前）。"""
    seen_hash: set = set()
    seen_url_title: set = set()
    out: List[int] = []
    for i in ranked_idx:
        ch = chunks[i]
        h = ch.content_hash
        ut = f"{(ch.url or '').lower()}|{(ch.title or '').lower()}"
        if h and h in seen_hash:
            continue
        if ch.url and ut in seen_url_title:
            continue
        if h:
            seen_hash.add(h)
        if ch.url:
            seen_url_title.add(ut)
        # 同文件只保留前 2 个最高分块，避免一整篇霸屏
        same_file = sum(1 for j in out if chunks[j].path == ch.path)
        if same_file >= 2:
            continue
        out.append(i)
    return out


def _try_vector_ranks(query: str, chunks: List[Chunk], *, top_n: int = 20) -> List[int]:
    """
    可选向量通道：本地 Chroma 有数据且能拿到 query embedding 时参与融合。
    任何失败静默返回 []，不阻断主路径。
    """
    if (os.getenv("AGENT_KB_VECTOR") or "0").strip().lower() not in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return []
    try:
        from vendor.kb_vector_store import get_or_create_collection, query as chroma_query
        from vendor.kb_embeddings import embed_query_vector

        col = get_or_create_collection()
        if col is None:
            return []
        # embed_query_vector 自带 client；旧代码误调 embed_texts/get_collection 会恒失败
        q_emb = embed_query_vector(query)
        if not q_emb:
            return []
        hits = chroma_query(col, query_embedding=q_emb, top_k=top_n)
        # 将向量命中映射到 chunk index（按 path / id）
        path_to_idxs: Dict[str, List[int]] = {}
        for i, ch in enumerate(chunks):
            path_to_idxs.setdefault(ch.rel, []).append(i)
            path_to_idxs.setdefault(ch.path.name, []).append(i)
        ranked: List[int] = []
        seen = set()
        for h in hits or []:
            meta = getattr(h, "metadata", None) or {}
            if isinstance(h, dict):
                meta = h.get("metadata") or h
            sp = ""
            if isinstance(meta, dict):
                sp = str(meta.get("source_path") or meta.get("path") or meta.get("id") or "")
            cands = path_to_idxs.get(sp) or path_to_idxs.get(Path(sp).name if sp else "") or []
            for idx in cands:
                if idx not in seen:
                    seen.add(idx)
                    ranked.append(idx)
                    break
            if len(ranked) >= top_n:
                break
        return ranked
    except Exception as e:
        logger.debug("vector channel skipped: %s", e)
        return []


def search_local_kb(query: str, *, top_k: int = 6) -> Dict[str, Any]:
    """企业级混合检索：BM25 + 结构加权 + RRF；可选向量通道。"""
    q = (query or "").strip()
    q_tokens = _expand_query_tokens(q)
    if not q or not q_tokens:
        return {"ok": False, "hits": 0, "sources": [], "kb_block": "", "error": "空查询"}

    chunks = build_chunk_index()
    if not chunks:
        return {
            "ok": True,
            "hits": 0,
            "sources": [],
            "kb_block": "",
            "warning": "本地知识库为空",
            "mode": "hybrid_local",
        }

    bm25 = _bm25_scores(chunks, q_tokens)
    struct = _structural_scores(chunks, q_tokens, q)

    bm25_rank = sorted(bm25.keys(), key=lambda i: -bm25[i])
    struct_rank = sorted(struct.keys(), key=lambda i: -struct[i])
    vector_rank = _try_vector_ranks(q, chunks)

    weights = [1.0, 0.85]
    lists = [bm25_rank, struct_rank]
    channels = ["bm25", "structural"]
    if vector_rank:
        lists.append(vector_rank)
        weights.append(0.7)
        channels.append("vector")

    fused = _rrf_fuse(lists, weights=weights)
    if not fused:
        return {
            "ok": True,
            "hits": 0,
            "sources": [],
            "kb_block": "",
            "warning": "本地知识库无命中",
            "mode": "hybrid_local",
            "channels": channels,
        }

    ranked = sorted(fused.keys(), key=lambda i: (-fused[i], -bm25.get(i, 0.0)))
    ranked = _dedupe_chunks(chunks, ranked)

    # 引用门槛：相对 top 分过低的弱相关不注入（抑制噪声引用）
    policy = _kb_policy()
    min_ratio = float(policy.get("min_score_ratio") or 0.55)
    min_ratio = max(0.1, min(min_ratio, 0.95))
    if ranked:
        top_score = float(fused.get(ranked[0], 0.0)) or 1e-9
        filtered = [i for i in ranked if float(fused.get(i, 0.0)) >= top_score * min_ratio]
        ranked = filtered or ranked[:1]

    top = ranked[: max(1, min(int(top_k or 6), 12))]

    sources: List[Dict[str, Any]] = []
    citations: List[Dict[str, Any]] = []
    snippets: List[str] = []
    for rank_i, i in enumerate(top, 1):
        ch = chunks[i]
        excerpt = _hit_excerpt(ch.text, q_tokens)
        score = float(fused.get(i, 0.0))
        src = {
            "source_path": ch.rel,
            "title": ch.title,
            "heading": ch.heading,
            "chunk_id": ch.chunk_id,
            "score": round(score, 6),
            "bm25": round(float(bm25.get(i, 0.0)), 4),
            "structural": round(float(struct.get(i, 0.0)), 4),
            "url": ch.url,
            "tags": ch.tags,
            "depth": ch.depth,
            "age_days": round(ch.age_days, 1),
            "kb_bucket": "local_wiki" if ch.is_wiki else "local_raw",
            "excerpt": excerpt,
            "rank": rank_i,
        }
        sources.append(src)
        # 机读引用字段（验收/前端/日志统一认这套键）
        citations.append(
            {
                "source_path": ch.rel,
                "chunk_id": ch.chunk_id,
                "score": round(score, 6),
                "excerpt": excerpt,
                "title": ch.title or ch.heading or "",
                "url": ch.url or "",
                "rank": rank_i,
            }
        )
        head_line = (ch.heading or ch.title or "未命名条目").strip()
        bucket_label = "专栏" if ch.is_wiki else "原始语料"
        # 给人读 / 给模型读的引用块：不要 dump kb_bucket=... 机读串
        bit = [f"### 参考资料 {rank_i} · {head_line}", f"来源：{bucket_label}"]
        if ch.url:
            bit.append(f"链接：{ch.url}")
        bit.append("")
        bit.append(excerpt.strip() or "（无摘录）")
        snippets.append("\n".join(bit))

    return {
        "ok": True,
        "hits": len(sources),
        "sources": sources,
        "citations": citations,
        "kb_block": "\n\n".join(snippets).strip(),
        "mode": "hybrid_local",
        "channels": channels,
        "index_chunks": len(chunks),
        "skipped_thin": int(_INDEX_CACHE.get("skipped_thin") or 0),
        "policy": {
            "exclude_thin": policy.get("exclude_thin"),
            "stale_days": policy.get("stale_days"),
            "min_score_ratio": min_ratio,
        },
        "format_hint": (
            "【格式提醒】优先依据上方「参考资料」作答；无片段则明确说明未在知识库中找到。"
            "所有代码、命令、配置、JSON、SQL、请求示例、终端输出必须用 "
            "Markdown fenced code block（```lang ... ```）包裹。"
            "正文用简洁 Markdown，段落之间最多空一行。"
            "文末可用「参考资料」列出标题（可带链接）；"
            "不要粘贴 source_path、chunk_id、kb_bucket、score 等机读字段，也不要复述 invoke/DSML/create_plan 原文。"
        ),
    }
