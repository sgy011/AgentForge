"""知识库向量存储：ChromaDB 集合创建、检索与写入。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class KBHit:
    id: str
    text: str
    score: float
    metadata: Dict[str, Any]


def _kb_dir() -> Path:
    try:
        from config import KB_CHROMA_DIR
        return Path(KB_CHROMA_DIR).resolve()
    except Exception:
        root = Path(__file__).resolve().parent.parent
        return (root / "workspace" / "kb_chroma").resolve()


def _prefer_pysqlite3() -> None:
    """老系统自带 sqlite<3.35 时，Chroma 会拒载；优先用 pysqlite3-binary。"""
    try:
        import pysqlite3  # type: ignore

        import sys

        sys.modules["sqlite3"] = pysqlite3
    except Exception:
        pass


def _require_chromadb():
    # 必须在 import chromadb 之前关闭遥测。
    # 否则在部分 Python 版本/依赖组合下会 import posthog 并触发
    # TypeError: 'type' object is not subscriptable（常见于 Python<3.9）。
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    os.environ.setdefault("CHROMA_TELEMETRY", "false")
    os.environ.setdefault("CHROMA_ANONYMIZED_TELEMETRY", "false")
    os.environ.setdefault("POSTHOG_DISABLED", "1")
    _prefer_pysqlite3()
    try:
        import chromadb  # type: ignore

        return chromadb
    except ImportError as e:
        raise RuntimeError("未安装 chromadb，请执行：pip install chromadb") from e


def get_or_create_collection(*, name: str = "ai_courses") -> Any:
    chromadb = _require_chromadb()
    d = _kb_dir()
    d.mkdir(parents=True, exist_ok=True)
    # 禁用 Chroma 遥测，避免在部分 Python 版本下引入 posthog 导致类型注解不兼容错误
    try:
        from chromadb.config import Settings  # type: ignore

        settings = Settings(anonymized_telemetry=False)
        client = chromadb.PersistentClient(path=str(d), settings=settings)
    except Exception:
        # 兼容旧版本 chromadb：若不支持 settings 参数则退回默认构造
        client = chromadb.PersistentClient(path=str(d))
    return client.get_or_create_collection(name=name, metadata={"hnsw:space": "cosine"})


def upsert_texts(
    collection: Any,
    *,
    ids: List[str],
    texts: List[str],
    metadatas: List[Dict[str, Any]],
    embeddings: List[List[float]],
) -> None:
    if not ids:
        return
    collection.upsert(ids=ids, documents=texts, metadatas=metadatas, embeddings=embeddings)


def delete_ids(collection: Any, ids: List[str]) -> int:
    """按 id 批量删除；返回实际提交删除数量。"""
    if not ids:
        return 0
    # Chroma 单次删除不宜过大
    n = 0
    batch = 500
    for i in range(0, len(ids), batch):
        part = ids[i : i + batch]
        collection.delete(ids=part)
        n += len(part)
    return n


def list_all_metadatas(collection: Any) -> List[tuple]:
    """返回 [(id, metadata), ...]。"""
    try:
        res = collection.get(include=["metadatas"])
    except Exception:
        res = collection.get()
    ids = list(res.get("ids") or [])
    metas = list(res.get("metadatas") or [])
    out = []
    for i, cid in enumerate(ids):
        meta = metas[i] if i < len(metas) and isinstance(metas[i], dict) else {}
        out.append((str(cid), dict(meta or {})))
    return out


def query(
    collection: Any,
    *,
    query_embedding: List[float],
    top_k: int = 6,
    where: Optional[Dict[str, Any]] = None,
) -> List[KBHit]:
    kwargs: Dict[str, Any] = {
        "query_embeddings": [query_embedding],
        "n_results": int(top_k),
    }
    if where:
        kwargs["where"] = where
    res = collection.query(**kwargs)
    # Chroma returns lists-of-lists
    ids = (res.get("ids") or [[]])[0]
    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    dists = (res.get("distances") or [[]])[0]
    out: List[KBHit] = []
    for i in range(len(ids)):
        dist = float(dists[i]) if i < len(dists) else 0.0
        # cosine distance -> score
        score = 1.0 - dist
        out.append(
            KBHit(
                id=str(ids[i]),
                text=str(docs[i] or ""),
                score=score,
                metadata=dict(metas[i] or {}),
            )
        )
    return out

