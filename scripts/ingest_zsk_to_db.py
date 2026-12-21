# -*- coding: utf-8 -*-
"""把 zsk 文档写入 SQLite（kb_docs.db），可选再跑向量入库。

用法：
  cd /boot/SGY/ToolStack
  PYTHONPATH=. .venv/bin/python scripts/ingest_zsk_to_db.py
  PYTHONPATH=. .venv/bin/python scripts/ingest_zsk_to_db.py --also-vector
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--also-vector", action="store_true", help="同时尝试写入 kb_chroma")
    ap.add_argument("--roots", nargs="*", default=None)
    args = ap.parse_args()

    from services import kb_sqlite_index

    roots = None
    if args.roots:
        roots = [ROOT / r for r in args.roots]
    out = kb_sqlite_index.rebuild_index(roots=roots, clear=True)
    print(out)
    st = kb_sqlite_index.stats()
    print("stats", st)
    sample = kb_sqlite_index.search("RAG 检索", limit=5)
    print("search_sample", sample.get("mode"), sample.get("count"))
    for it in (sample.get("items") or [])[:5]:
        print(" ", it.get("title"), it.get("path"))

    if args.also_vector:
        try:
            from vendor.kb_ingest_pipeline import run_kb_ingest
            from vendor.kb_vector_store import delete_ids, get_or_create_collection, list_all_metadatas

            col = get_or_create_collection()
            old = [cid for cid, _ in list_all_metadatas(col)]
            if old:
                delete_ids(col, old)
            roots_spec = args.roots or ["workspace/zsk/wiki"]
            vec = run_kb_ingest(ROOT, roots_spec=roots_spec)
            print("vector", {k: vec.get(k) for k in ("success", "upserted_chunks", "files_scanned", "embed_model")})
        except Exception as e:
            print("vector_skip", type(e).__name__, e)
            return 0
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
