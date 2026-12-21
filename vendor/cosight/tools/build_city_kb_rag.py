#!/usr/bin/env python
# coding=utf-8
"""从 Word 语料构建城市知识库 RAG 向量索引。

Usage:
  # 将分篇合并为单一 Word，并重建索引
  python tools/build_city_kb_rag.py --city chengdu --merge --force

  # 已有「成都市政务知识库.docx」，只重建索引
  python tools/build_city_kb_rag.py --city chengdu --force
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(level=logging.INFO, format="[%(asctime)s][build-kb-rag][%(levelname)s] %(message)s")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build city KB RAG index from Word docs")
    parser.add_argument("--city", default="chengdu", help="city_code, default chengdu")
    parser.add_argument("--force", action="store_true", help="force rebuild")
    parser.add_argument("--merge", action="store_true", help="merge part docs into one Word first")
    parser.add_argument("--merge-only", action="store_true", help="only merge Word, skip embedding")
    args = parser.parse_args()

    from tools.city_kb_word import docs_dir, merged_doc_path, merge_docs_to_one, load_docs_as_articles

    if args.merge or args.merge_only:
        info = merge_docs_to_one(args.city, remove_parts=True)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        if args.merge_only:
            return 0

    from tools.kb_rag import build_index, _model, _base_url, _token

    if not _token():
        print("ERROR: MODELSCOPE_TOKEN 未配置（请写入 .env）", file=sys.stderr)
        return 1

    docs = docs_dir(args.city)
    arts = load_docs_as_articles(args.city, prefer_merged=True)
    if not arts:
        print(f"ERROR: 未找到 Word 语料: {docs}", file=sys.stderr)
        print("提示: python tools/build_city_kb_rag.py --city chengdu --merge --force", file=sys.stderr)
        return 1

    print(f"model={_model()}")
    print(f"base_url={_base_url()}")
    print(f"city={args.city} articles={len(arts)} merged={merged_doc_path(args.city).name} force={args.force}")
    result = build_index(args.city, force=bool(args.force), export_word=False)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"Word: {merged_doc_path(args.city)}")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
