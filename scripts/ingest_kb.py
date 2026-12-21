# -*- coding: utf-8 -*-
"""将 workspace/zsk（默认 wiki）文档向量化写入 workspace/kb_chroma。

用法：
  cd /boot/SGY/ToolStack
  PYTHONPATH=. .venv/bin/python scripts/ingest_kb.py
  PYTHONPATH=. .venv/bin/python scripts/ingest_kb.py --roots workspace/zsk/wiki
  PYTHONPATH=. .venv/bin/python scripts/ingest_kb.py --no-clear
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
    ap.add_argument(
        "--roots",
        nargs="*",
        default=None,
        help="相对项目根的扫描目录；默认用 pipeline 内 DEFAULT_KB_ROOTS（含 wiki）",
    )
    ap.add_argument(
        "--no-clear",
        action="store_true",
        help="不清空旧向量（默认清空，避免残留路径抢排名）",
    )
    ap.add_argument("--top-n", type=int, default=999999)
    args = ap.parse_args()

    from vendor.kb_ingest_pipeline import run_kb_ingest
    from vendor.kb_vector_store import delete_ids, get_or_create_collection, list_all_metadatas

    if not args.no_clear:
        col = get_or_create_collection()
        old = [cid for cid, _ in list_all_metadatas(col)]
        if old:
            delete_ids(col, old)
            print(f"cleared {len(old)} old chunks")

    result = run_kb_ingest(ROOT, roots_spec=args.roots, top_n=args.top_n)
    print("roots", result.get("roots"))
    print("files_scanned", result.get("files_scanned"))
    print("upserted_chunks", result.get("upserted_chunks"))
    print("counts", result.get("counts"))
    print("embed_model", result.get("embed_model"))
    print("kb_dir", result.get("kb_dir"))
    print("catalog_file_count", result.get("catalog_file_count"))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
