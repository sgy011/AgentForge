# -*- coding: utf-8 -*-
"""DeepWiki / 手工导出的「代码仓库 Wiki」入库。

定位：按需生成的代码透视文档（非主干教材）。
将 markdown 目录写入 workspace/zsk/wiki/07_repo_wikis/{slug}/。

用法：
  1) 用 deepwiki-open（或其它工具）对目标仓库生成 wiki md
  2) 调用 ingest_repo_wiki(source_dir, repo="owner/name")
  或 POST /api/kb/repo-wiki/ingest

参考：https://github.com/AsyncFuncAI/deepwiki-open
"""
from __future__ import annotations

import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


def _paths() -> Dict[str, Path]:
    try:
        from config import KB_DOCS_DIR

        zsk = Path(KB_DOCS_DIR)
    except Exception:
        zsk = Path(__file__).resolve().parent.parent / "workspace" / "zsk"
    root = zsk / "wiki" / "07_repo_wikis"
    root.mkdir(parents=True, exist_ok=True)
    return {"zsk": zsk, "root": root}


def _slug(repo: str) -> str:
    s = (repo or "").strip().replace("\\", "/")
    s = s.rstrip("/")
    if s.endswith(".git"):
        s = s[:-4]
    if "github.com/" in s:
        s = s.split("github.com/", 1)[1]
    s = re.sub(r"[^\w.\-/]+", "_", s)
    s = s.replace("/", "__")
    return (s or "repo")[:80]


def _parse_title(text: str, fallback: str) -> str:
    m = re.match(r"^---\s*\n([\s\S]*?)\n---\s*\n", text)
    if m:
        tm = re.search(r"^title:\s*(.+)$", m.group(1), re.M)
        if tm:
            return tm.group(1).strip().strip("\"'")
    hm = re.search(r"^#\s+(.+)$", text, re.M)
    if hm:
        return hm.group(1).strip()
    return fallback


def _strip_fm(text: str) -> str:
    m = re.match(r"^---\s*\n[\s\S]*?\n---\s*\n?", text)
    return text[m.end() :].lstrip("\n") if m else text


def ingest_repo_wiki(
    source_dir: str | Path,
    *,
    repo: str,
    clean: bool = True,
    refresh_index: bool = True,
    url: str = "",
) -> Dict[str, Any]:
    """把 source_dir 下 *.md 镜像到 07_repo_wikis/{slug}/。"""
    src = Path(source_dir)
    if not src.is_dir():
        return {"ok": False, "error": f"源目录不存在: {src}"}
    slug = _slug(repo)
    dest = _paths()["root"] / slug
    if clean and dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today = datetime.now().strftime("%Y-%m-%d")
    repo_url = url or (
        f"https://github.com/{repo.replace('__', '/')}"
        if "__" in slug
        else f"https://github.com/{repo}"
    )
    written = 0
    for md in src.rglob("*.md"):
        try:
            rel = md.relative_to(src).as_posix()
        except ValueError:
            continue
        if any(part.startswith(".") for part in Path(rel).parts):
            continue
        try:
            raw = md.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if len(raw.strip()) < 40:
            continue
        title = _parse_title(raw, md.stem)
        body = _strip_fm(raw)
        out = dest / Path(rel)
        out.parent.mkdir(parents=True, exist_ok=True)
        fm = (
            "---\n"
            f'title: "{title.replace(chr(34), "")[:120]}"\n'
            f"source_id: deepwiki_repo\n"
            f'source_name: "Repo Wiki ({repo})"\n'
            f"url: {repo_url}\n"
            f"kind: wiki\n"
            f"role: code_wiki\n"
            f"repo: {repo}\n"
            f"ingested_at: {today}\n"
            f'updated_at: "{now}"\n'
            f"depth: wiki_full\n"
            f"trust_level: secondary\n"
            f"quality_score: 70\n"
            f"tags: [AI, deepwiki, code_wiki, {slug}]\n"
            "---\n\n"
        )
        header = (
            f"# {title}\n\n"
            f"**角色**：代码 Wiki（按需生成；主干教材见 open-csai-wiki）\n\n"
            f"**仓库**：[{repo}]({repo_url})\n\n"
            "---\n\n"
        )
        out.write_text(fm + header + body, encoding="utf-8")
        written += 1

    overview = dest / "overview.md"
    if not overview.exists():
        overview.write_text(
            "\n".join(
                [
                    "---",
                    f'title: "{repo} 代码 Wiki 概览"',
                    "source_id: deepwiki_repo",
                    "role: code_wiki",
                    "depth: wiki_full",
                    f"tags: [AI, deepwiki, {slug}]",
                    "---",
                    "",
                    f"# {repo}",
                    "",
                    f"入库时间：{now}",
                    f"页数：{written}",
                    f"源目录：`{src}`",
                    "",
                    "由 DeepWiki 类工具生成后导入；用于理解代码结构，不替代体系化课程。",
                    "",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        written += 1

    index_info: Dict[str, Any] = {}
    if refresh_index:
        try:
            from services.kb_local_search import build_chunk_index

            chunks = build_chunk_index(force=True)
            hit = sum(
                1
                for c in chunks
                if "07_repo_wikis" in str(getattr(c, "rel", "") or "")
            )
            index_info = {"chunks_total": len(chunks), "repo_wiki_chunks": hit}
        except Exception as e:
            index_info = {"index_error": str(e)}

    return {
        "ok": True,
        "repo": repo,
        "slug": slug,
        "written": written,
        "dest": str(dest),
        "index": index_info,
    }


def list_repo_wikis() -> Dict[str, Any]:
    root = _paths()["root"]
    items: List[Dict[str, Any]] = []
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if not d.is_dir():
                continue
            n = sum(1 for _ in d.rglob("*.md"))
            items.append({"slug": d.name, "path": str(d), "pages": n})
    return {"ok": True, "items": items, "root": str(root)}


def deepwiki_hint() -> Dict[str, Any]:
    """返回如何用 deepwiki-open 生成后再入库的说明。"""
    return {
        "tool": "https://github.com/AsyncFuncAI/deepwiki-open",
        "steps": [
            "本地或 Docker 启动 deepwiki-open",
            "输入目标 GitHub/GitLab 仓库，生成 Wiki",
            "将导出的 markdown 目录路径传给 POST /api/kb/repo-wiki/ingest",
            "字段：source_dir、repo（如 huggingface/transformers）",
        ],
        "role": "code_wiki_on_demand",
        "not": "不要把 deepwiki-open 仓库本身当教材同步",
    }
