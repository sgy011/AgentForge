#!/usr/bin/env python
# coding=utf-8
"""
城市知识库 RAG：ModelScope Embedding + 本地 numpy 向量索引。

环境变量：
  MODELSCOPE_TOKEN / MODELSCOPE_BASE_URL / KB_EMBED_MODEL
索引落盘：data/city_kb/<city>/rag_index/{vectors.npz, chunks.json, meta.json}
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger("kb-rag")

ROOT = Path(__file__).resolve().parent.parent
KB_ROOT = ROOT / "data" / "city_kb"

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except Exception:
    pass

_DEFAULT_BASE = "https://api-inference.modelscope.cn/v1"
_DEFAULT_MODEL = "Qwen/Qwen3-Embedding-8B"
_BATCH = 8
# 建索引可用较长超时；在线检索 query embedding 用较短超时，避免 Actor 卡住数十分钟
_TIMEOUT = float(os.getenv("KB_EMBED_TIMEOUT", "60") or "60")
_QUERY_TIMEOUT = float(os.getenv("KB_QUERY_EMBED_TIMEOUT", "20") or "20")

# 进程内缓存：city_code -> (vectors ndarray, chunks list, meta dict)
_index_cache: dict[str, tuple[Any, list[dict], dict]] = {}


def _token() -> str:
    return (
        os.getenv("MODELSCOPE_TOKEN")
        or os.getenv("MODELSCOPE_API_KEY")
        or os.getenv("MODELSCOPE_SDK_TOKEN")
        or ""
    ).strip()


def _base_url() -> str:
    return (os.getenv("MODELSCOPE_BASE_URL") or _DEFAULT_BASE).rstrip("/")


def _model() -> str:
    return (os.getenv("KB_EMBED_MODEL") or _DEFAULT_MODEL).strip()


def index_dir(city_code: str) -> Path:
    return KB_ROOT / city_code / "rag_index"


def docs_dir(city_code: str) -> Path:
    return KB_ROOT / city_code / "docs"


def meta_json_path(city_code: str) -> Path:
    return KB_ROOT / city_code / "meta.json"


def _corpus_fingerprint(city_code: str) -> str:
    from tools.city_kb_word import docs_fingerprint
    return f"word:{docs_fingerprint(city_code)}"


def _load_articles_for_index(city_code: str) -> tuple[list[dict], dict]:
    """仅从 Word docs/ 加载语料。返回 (articles, meta)。"""
    city_code = (city_code or "chengdu").strip().lower()
    meta: dict[str, Any] = {}
    mpath = meta_json_path(city_code)
    if mpath.is_file():
        try:
            meta = json.loads(mpath.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    from tools.city_kb_word import load_docs_as_articles
    articles = load_docs_as_articles(city_code)
    if not articles:
        raise FileNotFoundError(
            f"无可用 Word 语料：请将办事指南放入 {docs_dir(city_code)}/"
        )
    return articles, meta


def chunk_articles(articles: list[dict] | dict) -> list[dict]:
    """将每篇文章切成可嵌入的文本块（带 article_id）。"""
    if isinstance(articles, dict):
        article_list = articles.get("articles") or []
    else:
        article_list = articles

    chunks: list[dict] = []
    for art in article_list:
        aid = str(art.get("id") or "").strip()
        if not aid or aid.startswith("_"):
            continue
        topic = str(art.get("topic") or "")
        summary = str(art.get("summary") or "")
        content = str(art.get("content") or "")
        category = str(art.get("category") or "")
        tags = art.get("tags") or []
        materials = art.get("materials") or []
        steps = art.get("steps") or []
        notes = art.get("notes") or []
        channels = art.get("channels") or {}

        parts = [
            ("overview", f"主题：{topic}\n分类：{category}\n标签：{' '.join(map(str, tags))}\n摘要：{summary}\n正文：{content}"),
            ("materials", f"主题：{topic}\n所需材料：\n" + "\n".join(f"- {m}" for m in materials)),
            ("steps", f"主题：{topic}\n办理步骤：\n" + "\n".join(f"{i+1}. {s}" for i, s in enumerate(steps))),
            (
                "channels",
                f"主题：{topic}\n办理渠道：\n线上：{channels.get('online', '')}\n线下：{channels.get('offline', '')}\n"
                f"注意事项：\n" + "\n".join(f"- {n}" for n in notes),
            ),
        ]
        for kind, text in parts:
            text = re.sub(r"\s+", " ", text).strip()
            if len(text) < 8:
                continue
            chunks.append({
                "chunk_id": f"{aid}:{kind}",
                "article_id": aid,
                "kind": kind,
                "topic": topic,
                "text": text[:4000],
                "source_docx": art.get("source_docx"),
            })
    return chunks


def embed_texts(texts: list[str], timeout: float | None = None) -> list[list[float]]:
    """调用 ModelScope OpenAI 兼容 embeddings 接口。"""
    if not texts:
        return []
    token = _token()
    if not token:
        raise RuntimeError("MODELSCOPE_TOKEN 未配置")

    url = f"{_base_url()}/embeddings"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    model = _model()
    all_vecs: list[list[float] | None] = [None] * len(texts)
    req_timeout = float(timeout if timeout is not None else _TIMEOUT)

    with httpx.Client(timeout=req_timeout) as client:
        for start in range(0, len(texts), _BATCH):
            batch = texts[start: start + _BATCH]
            payload = {"model": model, "input": batch, "encoding_format": "float"}
            resp = client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                # 部分网关用 input 单字符串
                if len(batch) == 1:
                    payload = {"model": model, "input": batch[0], "encoding_format": "float"}
                    resp = client.post(url, headers=headers, json=payload)
                if resp.status_code >= 400:
                    raise RuntimeError(f"embedding HTTP {resp.status_code}: {resp.text[:400]}")
            data = resp.json()
            items = data.get("data") or []
            items = sorted(items, key=lambda x: int(x.get("index", 0)))
            if len(items) != len(batch):
                raise RuntimeError(f"embedding 返回条数不匹配: expect {len(batch)} got {len(items)}")
            for i, item in enumerate(items):
                emb = item.get("embedding")
                if not isinstance(emb, list) or not emb:
                    raise RuntimeError("embedding 为空")
                all_vecs[start + i] = emb

    return [v for v in all_vecs if v is not None]  # type: ignore[misc]


def _l2_normalize(mat: Any) -> Any:
    import numpy as np
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return mat / norms


def build_index(city_code: str, force: bool = False, export_word: bool = False) -> dict[str, Any]:
    """从 Word 文档构建向量索引。"""
    import numpy as np

    city_code = (city_code or "chengdu").strip().lower()
    # export_word 参数保留兼容旧 CLI，已忽略

    articles, city_meta = _load_articles_for_index(city_code)
    fp = _corpus_fingerprint(city_code)
    out_dir = index_dir(city_code)
    meta_path = out_dir / "meta.json"
    vec_path = out_dir / "vectors.npz"
    chunks_path = out_dir / "chunks.json"

    if not force and meta_path.is_file() and vec_path.is_file() and chunks_path.is_file():
        try:
            old = json.loads(meta_path.read_text(encoding="utf-8"))
            if old.get("fingerprint") == fp and old.get("model") == _model():
                logger.info("index up-to-date for %s source=word", city_code)
                return {"ok": True, "city_code": city_code, "skipped": True, "meta": old}
        except Exception:
            pass

    chunks = chunk_articles(articles)
    if not chunks:
        raise RuntimeError(f"无可用文章: {city_code}")

    texts = [c["text"] for c in chunks]
    logger.info(
        "embedding %d chunks for %s via %s (source=word)",
        len(texts), city_code, _model(),
    )
    vectors = embed_texts(texts)
    mat = _l2_normalize(np.asarray(vectors, dtype=np.float32))

    out_dir.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(vec_path, vectors=mat)
    chunks_path.write_text(json.dumps(chunks, ensure_ascii=False, indent=2), encoding="utf-8")
    meta = {
        "city_code": city_code,
        "model": _model(),
        "base_url": _base_url(),
        "fingerprint": fp,
        "source": "word",
        "docs_dir": str(docs_dir(city_code)),
        "article_count": len(articles),
        "chunk_count": len(chunks),
        "dim": int(mat.shape[1]),
        "kb_updated_at": city_meta.get("updated_at"),
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _index_cache.pop(city_code, None)
    logger.info("index built: %s chunks=%d dim=%d source=word", city_code, len(chunks), mat.shape[1])
    return {"ok": True, "city_code": city_code, "skipped": False, "meta": meta}


def load_index(city_code: str) -> tuple[Any, list[dict], dict] | None:
    import numpy as np

    city_code = (city_code or "chengdu").strip().lower()
    if city_code in _index_cache:
        return _index_cache[city_code]

    out_dir = index_dir(city_code)
    vec_path = out_dir / "vectors.npz"
    chunks_path = out_dir / "chunks.json"
    meta_path = out_dir / "meta.json"
    if not (vec_path.is_file() and chunks_path.is_file()):
        return None

    mat = np.load(vec_path)["vectors"]
    chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
    meta = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    _index_cache[city_code] = (mat, chunks, meta)
    return _index_cache[city_code]


def ensure_index(city_code: str, *, allow_rebuild: bool = True) -> bool:
    """若索引缺失则构建；成功返回 True。

    allow_rebuild=False 时仅加载已有索引，不在线重建（供检索路径使用，避免 Actor 长时间卡住）。
    """
    if load_index(city_code) is not None:
        if not allow_rebuild:
            return True
        try:
            _articles, _meta = _load_articles_for_index(city_code)
            loaded = load_index(city_code)
            assert loaded is not None
            fp = _corpus_fingerprint(city_code)
            if loaded[2].get("fingerprint") != fp:
                build_index(city_code, force=True)
            return True
        except Exception as e:
            logger.warning("ensure_index refresh failed: %s", e)
            return load_index(city_code) is not None
    if not allow_rebuild:
        return False
    try:
        build_index(city_code, force=True)
        return load_index(city_code) is not None
    except Exception as e:
        logger.warning("ensure_index build failed: %s", e)
        return False


def format_query_for_embed(query: str) -> str:
    """Qwen3-Embedding 推荐的检索 query 指令格式。"""
    q = (query or "").strip() or "政务办事"
    return (
        "Instruct: Given a Chinese citizen government-service question, "
        "retrieve the matching official service guide passage.\n"
        f"Query: {q}"
    )


def search_article_ids(
    city_code: str,
    query: str,
    top_k: int = 5,
    min_score: float = 0.25,
) -> list[tuple[str, float]]:
    """
    RAG 检索，返回 [(article_id, score), ...]（按文章聚合，取最高 chunk 分）。
    在线路径不重建索引；仅使用已落盘向量 + 短超时 query embedding。
    """
    import numpy as np

    loaded = load_index(city_code)
    if loaded is None:
        # 检索路径禁止全量 rebuild（可能数分钟）；索引缺失由调用方关键词回退
        if not ensure_index(city_code, allow_rebuild=False):
            raise RuntimeError("RAG 索引不可用（请先执行 python tools/build_city_kb_rag.py）")
        loaded = load_index(city_code)
    if loaded is None:
        raise RuntimeError("RAG 索引加载失败")

    mat, chunks, _meta = loaded
    q_vecs = embed_texts([format_query_for_embed(query)], timeout=_QUERY_TIMEOUT)
    q = np.asarray(q_vecs[0], dtype=np.float32)
    q = q / max(float(np.linalg.norm(q)), 1e-12)
    scores = mat @ q  # already L2-normalized rows

    # 每个 chunk 的相似度；再按 article 取 max
    best: dict[str, float] = {}
    for i, chunk in enumerate(chunks):
        aid = str(chunk.get("article_id") or "")
        if not aid:
            continue
        s = float(scores[i])
        # 主题字面重合轻微加权（不依赖关键词全量打分）
        topic = str(chunk.get("topic") or "")
        q_raw = (query or "").strip()
        if q_raw and q_raw in topic:
            s = min(1.0, s + 0.08)
        elif topic and any(tok in topic for tok in re.findall(r"[\u4e00-\u9fff]{2,}", q_raw)[:6]):
            s = min(1.0, s + 0.03)
        if aid not in best or s > best[aid]:
            best[aid] = s

    ranked = sorted(best.items(), key=lambda x: x[1], reverse=True)
    out = [(aid, sc) for aid, sc in ranked if sc >= min_score][: max(1, top_k)]
    if not out and ranked:
        # 阈值过高时仍返回最高的几条
        out = ranked[: max(1, top_k)]
    return out


def _keyword_tokens(query: str) -> list[str]:
    """中文无空格：用 2~4 字滑窗 + 英文词，避免整句被当成单一 token。"""
    q = (query or "").strip()
    if not q:
        return []
    chars = re.findall(r"[\u4e00-\u9fff]", q)
    grams: list[str] = []
    seen: set[str] = set()
    for n in (4, 3, 2):
        for i in range(0, max(0, len(chars) - n + 1)):
            g = "".join(chars[i: i + n])
            if g not in seen:
                seen.add(g)
                grams.append(g)
    for t in re.findall(r"[A-Za-z0-9_]{2,}", q):
        if t not in seen:
            seen.add(t)
            grams.append(t)
    # 优先较长 gram，限制数量
    return grams[:48]


def keyword_search_article_ids(
    articles: list[dict],
    query: str,
    top_k: int = 5,
) -> list[tuple[str, float]]:
    """无 embedding 的关键词打分回退，供 RAG 超时/失败时使用。"""
    q = (query or "").strip()
    if not q or not articles:
        return []
    tokens = _keyword_tokens(q)
    if not tokens:
        tokens = [q]

    scored: list[tuple[str, float]] = []
    for art in articles:
        aid = str(art.get("id") or "").strip()
        if not aid or aid.startswith("_"):
            continue
        topic = str(art.get("topic") or "")
        tags = [str(t) for t in (art.get("tags") or [])]
        blob = " ".join([
            topic,
            str(art.get("category") or ""),
            str(art.get("summary") or ""),
            " ".join(tags),
            str(art.get("content") or "")[:800],
            " ".join(map(str, art.get("materials") or [])),
        ])
        hits = sum(1 for t in tokens if t in blob)
        # 主题/标签出现在查询中也计分（双向）
        if topic and topic in q:
            hits += 3
        hits += sum(1 for t in tags if t and t in q)
        if hits <= 0:
            continue
        bonus = 0.35 if topic and (topic in q or q in topic) else 0.0
        score = min(0.99, 0.3 + 0.04 * hits + bonus)
        scored.append((aid, score))

    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[: max(1, top_k)]
