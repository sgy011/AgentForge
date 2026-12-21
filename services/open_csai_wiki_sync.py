# -*- coding: utf-8 -*-
"""将 Explorer-Dong/open-csai-wiki 的 AI 笔记同步进本地 zsk 知识库。

默认只同步 docs/llm（大模型）与 docs/base（基础知识，含人工智能），
写入 workspace/zsk/wiki/05_open_csai/，供 search_local_kb 检索。

来源：https://github.com/Explorer-Dong/open-csai-wiki
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

DEFAULT_REPO = "https://github.com/Explorer-Dong/open-csai-wiki.git"
DEFAULT_SECTIONS = ("llm", "base")  # AI 相关主板块
REPO_NAME = "open-csai-wiki"


def _cfg(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _enabled() -> bool:
    flag = _cfg("OPEN_CSAI_WIKI_ENABLED", "1").lower()
    return flag not in ("0", "false", "no", "off", "disabled")


def _sections() -> List[str]:
    raw = _cfg("OPEN_CSAI_WIKI_SECTIONS", ",".join(DEFAULT_SECTIONS))
    parts = [p.strip().strip("/").lower() for p in raw.split(",") if p.strip()]
    if "all" in parts:
        return ["base", "ds-and-algo", "develop", "llm"]
    return parts or list(DEFAULT_SECTIONS)


def _repo_url() -> str:
    return _cfg("OPEN_CSAI_WIKI_REPO", DEFAULT_REPO)


def _paths() -> Dict[str, Path]:
    try:
        from config import KB_DOCS_DIR, WORKSPACE

        workspace = Path(WORKSPACE)
        zsk = Path(KB_DOCS_DIR)
    except Exception:
        root = Path(__file__).resolve().parent.parent
        workspace = root / "workspace"
        zsk = workspace / "zsk"
    clone = workspace / "external" / REPO_NAME
    mirror = zsk / "wiki" / "05_open_csai"
    return {"workspace": workspace, "zsk": zsk, "clone": clone, "mirror": mirror}


def _run_git(args: List[str], cwd: Optional[Path] = None) -> Tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return int(proc.returncode), out
    except FileNotFoundError:
        return 127, "git 未安装或不在 PATH"
    except subprocess.TimeoutExpired:
        return 124, "git 超时"


def ensure_clone(*, force_pull: bool = True) -> Dict[str, Any]:
    """浅克隆或 pull 最新 main。"""
    p = _paths()
    clone = p["clone"]
    clone.parent.mkdir(parents=True, exist_ok=True)
    url = _repo_url()
    if (clone / ".git").is_dir():
        if force_pull:
            code, out = _run_git(["pull", "--ff-only"], cwd=clone)
            if code != 0:
                # 浅克隆可能需重新 fetch
                code2, out2 = _run_git(
                    ["fetch", "--depth", "1", "origin", "main"], cwd=clone
                )
                if code2 == 0:
                    _run_git(["reset", "--hard", "origin/main"], cwd=clone)
                    return {"ok": True, "action": "fetch_reset", "path": str(clone), "log": out2}
                return {"ok": False, "action": "pull", "error": out or out2, "path": str(clone)}
            return {"ok": True, "action": "pull", "path": str(clone), "log": out[:500]}
        return {"ok": True, "action": "exists", "path": str(clone)}

    code, out = _run_git(
        ["clone", "--depth", "1", "--branch", "main", url, str(clone)]
    )
    if code != 0:
        return {"ok": False, "action": "clone", "error": out, "path": str(clone)}
    return {"ok": True, "action": "clone", "path": str(clone), "log": out[:500]}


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


def _strip_frontmatter(text: str) -> str:
    m = re.match(r"^---\s*\n[\s\S]*?\n---\s*\n?", text)
    if m:
        return text[m.end() :].lstrip("\n")
    return text


def _slug_from_rel(rel: str) -> str:
    s = rel.replace("\\", "/").replace("/", "__")
    s = re.sub(r"[^\w\u4e00-\u9fff\-_.]+", "_", s, flags=re.U)
    s = re.sub(r"_+", "_", s).strip("_")
    if s.lower().endswith(".md"):
        s = s[:-3]
    return (s or "page")[:120]


def _wiki_url(rel_posix: str) -> str:
    # https://wiki.dwj601.cn/llm/...
    path = rel_posix
    if path.endswith(".md"):
        path = path[:-3]
    if path.endswith("/index"):
        path = path[: -len("/index")] or path
    return f"https://wiki.dwj601.cn/{path}"


def _should_take(rel_posix: str, sections: Set[str]) -> bool:
    parts = rel_posix.split("/")
    if not parts:
        return False
    top = parts[0].lower()
    return top in sections


def mirror_docs(
    *,
    sections: Optional[List[str]] = None,
    clean: bool = True,
) -> Dict[str, Any]:
    """把 clone/docs 下指定板块镜像到 wiki/05_open_csai。"""
    p = _paths()
    docs = p["clone"] / "docs"
    mirror = p["mirror"]
    if not docs.is_dir():
        return {"ok": False, "error": f"docs 目录不存在: {docs}"}

    secs = set(s.lower() for s in (sections or _sections()))
    if clean and mirror.exists():
        shutil.rmtree(mirror, ignore_errors=True)
    mirror.mkdir(parents=True, exist_ok=True)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today = datetime.now().strftime("%Y-%m-%d")
    written = 0
    skipped = 0
    by_section: Dict[str, int] = {}

    for md in docs.rglob("*.md"):
        try:
            rel = md.relative_to(docs).as_posix()
        except ValueError:
            continue
        if rel in ("index.md", "contributing.md"):
            skipped += 1
            continue
        if not _should_take(rel, secs):
            skipped += 1
            continue
        try:
            raw = md.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            skipped += 1
            continue
        if len(raw.strip()) < 40:
            skipped += 1
            continue

        title = _parse_title(raw, md.stem)
        body = _strip_frontmatter(raw)
        section = rel.split("/", 1)[0]
        by_section[section] = by_section.get(section, 0) + 1
        out_name = _slug_from_rel(rel) + ".md"
        out_path = mirror / out_name
        # 保留子目录结构，便于浏览
        nested = mirror / Path(rel)
        nested.parent.mkdir(parents=True, exist_ok=True)
        out_path = nested

        fm = (
            "---\n"
            f'title: "{title.replace(chr(34), "")}"\n'
            f"source_id: open_csai_wiki\n"
            f'source_name: "斟知 open-csai-wiki"\n'
            f"url: {_wiki_url(rel)}\n"
            f"kind: wiki\n"
            f"section: {section}\n"
            f"published: \"\"\n"
            f"ingested_at: {today}\n"
            f'updated_at: "{now}"\n'
            f"depth: wiki_full\n"
            f"trust_level: secondary\n"
            f"quality_score: 85\n"
            f"tags: [AI, open-csai-wiki, {section}]\n"
            f"repo: Explorer-Dong/open-csai-wiki\n"
            "---\n\n"
        )
        header = (
            f"# {title}\n\n"
            f"**来源**：[open-csai-wiki](https://github.com/Explorer-Dong/open-csai-wiki) · "
            f"[在线]({_wiki_url(rel)})\n\n"
            f"**板块**：{section}\n\n"
            "---\n\n"
        )
        out_path.write_text(fm + header + body, encoding="utf-8")
        written += 1

    # 索引页
    index_lines = [
        "---",
        'title: "open-csai-wiki 镜像索引"',
        "source_id: open_csai_wiki",
        "depth: wiki_full",
        "tags: [AI, open-csai-wiki, index]",
        "---",
        "",
        "# 斟知 · open-csai-wiki（本地镜像）",
        "",
        f"同步时间：{now}",
        f"板块：{', '.join(sorted(secs))}",
        f"页数：{written}",
        "",
        "上游仓库：[Explorer-Dong/open-csai-wiki](https://github.com/Explorer-Dong/open-csai-wiki)",
        "在线站点：[wiki.dwj601.cn](https://wiki.dwj601.cn/)",
        "",
        "## 分板块统计",
        "",
    ]
    for k in sorted(by_section.keys()):
        index_lines.append(f"- `{k}`：{by_section[k]} 篇")
    (mirror / "00_index.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")

    return {
        "ok": True,
        "written": written,
        "skipped": skipped,
        "sections": sorted(secs),
        "by_section": by_section,
        "mirror": str(mirror),
    }


def sync_open_csai_wiki(
    *,
    pull: bool = True,
    sections: Optional[List[str]] = None,
    refresh_index: bool = True,
) -> Dict[str, Any]:
    """完整同步：clone/pull → 镜像 → 刷新检索索引。"""
    if not _enabled():
        return {"ok": False, "error": "OPEN_CSAI_WIKI_ENABLED=0，已跳过"}

    clone_res = ensure_clone(force_pull=pull)
    if not clone_res.get("ok"):
        return {"ok": False, "stage": "clone", **clone_res}

    mirror_res = mirror_docs(sections=sections, clean=True)
    if not mirror_res.get("ok"):
        return {"ok": False, "stage": "mirror", **mirror_res}

    index_info: Dict[str, Any] = {}
    if refresh_index:
        try:
            from services.kb_local_search import build_chunk_index

            chunks = build_chunk_index(force=True)
            # 统计命中镜像的 chunk
            hit = sum(
                1
                for c in chunks
                if "05_open_csai" in str(getattr(c, "rel", "") or "")
                or "open_csai" in str(getattr(c, "source_id", "") or "")
            )
            index_info = {"chunks_total": len(chunks), "open_csai_chunks": hit}
        except Exception as e:
            index_info = {"index_error": str(e)}

    return {
        "ok": True,
        "repo": _repo_url(),
        "clone": clone_res,
        "mirror": mirror_res,
        "index": index_info,
    }


def status() -> Dict[str, Any]:
    p = _paths()
    mirror = p["mirror"]
    n = 0
    if mirror.is_dir():
        n = sum(1 for _ in mirror.rglob("*.md"))
    return {
        "enabled": _enabled(),
        "repo": _repo_url(),
        "sections": _sections(),
        "clone_exists": (p["clone"] / ".git").is_dir(),
        "clone_path": str(p["clone"]),
        "mirror_path": str(mirror),
        "mirror_pages": n,
    }
