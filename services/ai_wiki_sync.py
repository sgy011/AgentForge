# -*- coding: utf-8 -*-
"""将 charliedream1/ai_wiki 工程向笔记精选同步进本地知识库。

定位：工程补充（非主干教材）。主干仍是 open-csai-wiki。
默认只镜像专业相关目录（数学 / ML·DL·RL / 模态应用 / LLM·RAG·Agent / 工具），
排除育儿、副业、招聘等非专业内容。

写入：workspace/zsk/wiki/06_ai_wiki/
来源：https://github.com/charliedream1/ai_wiki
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

DEFAULT_REPO = "https://github.com/charliedream1/ai_wiki.git"
DEFAULT_BRANCH = "master"
REPO_NAME = "ai_wiki"

# 目录名前缀白名单（专业学习相关）
DEFAULT_PREFIXES = (
    "06",  # 向量数据库
    "07",  # 图数据库
    "10",  # 数学 / 理论
    "11",  # 机器学习
    "12",  # 深度学习
    "13",  # 强化学习
    "14",  # 图网络
    "15",  # 数据工程
    "20",  # 图像
    "21",  # NLP
    "22",  # 音频
    "23",  # 时序
    "24",  # 视频
    "31",  # LLM
    "32",  # 多模态
    "33",  # 图像视频生成
    "34",  # Prompt
    "35",  # RAG
    "36",  # Agent
    "37",  # 其它应用
    "38",  # 开发工具
    "39",  # 具身智能
    "40",  # DL 工具
    "41",  # 显卡
    "42",  # 数据接口
    "51",  # 知识点精要·DL
    "52",  # 知识点精要·NLP
)

# 明显的分区标题目录（下划线很多且无实质内容名）可仍同步其子树，但跳过自身空 README
_SKIP_TOP_MARKERS = re.compile(r"^\d+_{4,}")


def _cfg(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _enabled() -> bool:
    flag = _cfg("AI_WIKI_ENABLED", "1").lower()
    return flag not in ("0", "false", "no", "off", "disabled")


def _prefixes() -> List[str]:
    raw = _cfg("AI_WIKI_PREFIXES", ",".join(DEFAULT_PREFIXES))
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return parts or list(DEFAULT_PREFIXES)


def _repo_url() -> str:
    return _cfg("AI_WIKI_REPO", DEFAULT_REPO)


def _branch() -> str:
    return _cfg("AI_WIKI_BRANCH", DEFAULT_BRANCH) or DEFAULT_BRANCH


def _paths() -> Dict[str, Path]:
    try:
        from config import KB_DOCS_DIR, WORKSPACE

        workspace = Path(WORKSPACE)
        zsk = Path(KB_DOCS_DIR)
    except Exception:
        root = Path(__file__).resolve().parent.parent
        workspace = root / "workspace"
        zsk = workspace / "zsk"
    return {
        "workspace": workspace,
        "zsk": zsk,
        "clone": workspace / "external" / REPO_NAME,
        "mirror": zsk / "wiki" / "06_ai_wiki",
    }


def _run_git(args: List[str], cwd: Optional[Path] = None) -> Tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
        )
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return int(proc.returncode), out
    except FileNotFoundError:
        return 127, "git 未安装或不在 PATH"
    except subprocess.TimeoutExpired:
        return 124, "git 超时"


def ensure_clone(*, force_pull: bool = True) -> Dict[str, Any]:
    p = _paths()
    clone = p["clone"]
    clone.parent.mkdir(parents=True, exist_ok=True)
    url = _repo_url()
    branch = _branch()
    if (clone / ".git").is_dir():
        if force_pull:
            code, out = _run_git(["pull", "--ff-only"], cwd=clone)
            if code != 0:
                code2, out2 = _run_git(
                    ["fetch", "--depth", "1", "origin", branch], cwd=clone
                )
                if code2 == 0:
                    _run_git(["reset", "--hard", f"origin/{branch}"], cwd=clone)
                    return {
                        "ok": True,
                        "action": "fetch_reset",
                        "path": str(clone),
                        "log": out2[:500],
                    }
                return {
                    "ok": False,
                    "action": "pull",
                    "error": out or out2,
                    "path": str(clone),
                }
            return {"ok": True, "action": "pull", "path": str(clone), "log": out[:500]}
        return {"ok": True, "action": "exists", "path": str(clone)}

    code, out = _run_git(
        ["clone", "--depth", "1", "--branch", branch, url, str(clone)]
    )
    if code != 0:
        # 部分镜像可能默认分支名不同
        code, out = _run_git(["clone", "--depth", "1", url, str(clone)])
        if code != 0:
            return {"ok": False, "action": "clone", "error": out, "path": str(clone)}
    return {"ok": True, "action": "clone", "path": str(clone), "log": out[:500]}


def _top_allowed(name: str, prefixes: Set[str]) -> bool:
    if name.startswith("."):
        return False
    if name in ("README.md", "README_EN.md"):
        return False
    # 分区标题目录：10______机器_深度_学习… —— 允许进入以扫子树，但通常无 md
    for pref in prefixes:
        if name == pref or name.startswith(pref + "_") or name.startswith(pref + "______"):
            return True
    return False


def _parse_title(text: str, fallback: str) -> str:
    m = re.match(r"^---\s*\n([\s\S]*?)\n---\s*\n", text)
    if m:
        tm = re.search(r"^title:\s*(.+)$", m.group(1), re.M)
        if tm:
            return tm.group(1).strip().strip("\"'")
    hm = re.search(r"^#\s+(.+)$", text, re.M)
    if hm:
        return hm.group(1).strip()
    # 很多页用文件名当标题
    return re.sub(r"^\d+[_\-]*", "", fallback).replace("_", " ").strip() or fallback


def _strip_frontmatter(text: str) -> str:
    m = re.match(r"^---\s*\n[\s\S]*?\n---\s*\n?", text)
    if m:
        return text[m.end() :].lstrip("\n")
    return text


def _github_blob_url(rel_posix: str) -> str:
    return (
        f"https://github.com/charliedream1/ai_wiki/blob/{_branch()}/"
        f"{rel_posix}"
    )


def mirror_docs(*, clean: bool = True) -> Dict[str, Any]:
    p = _paths()
    root = p["clone"]
    mirror = p["mirror"]
    if not root.is_dir():
        return {"ok": False, "error": f"clone 不存在: {root}"}

    prefixes = set(_prefixes())
    if clean and mirror.exists():
        shutil.rmtree(mirror, ignore_errors=True)
    mirror.mkdir(parents=True, exist_ok=True)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today = datetime.now().strftime("%Y-%m-%d")
    written = 0
    skipped = 0
    by_top: Dict[str, int] = {}

    # 仅遍历白名单顶层目录
    tops = [
        d
        for d in root.iterdir()
        if d.is_dir() and _top_allowed(d.name, prefixes)
    ]
    for top in tops:
        for md in top.rglob("*.md"):
            try:
                rel = md.relative_to(root).as_posix()
            except ValueError:
                skipped += 1
                continue
            try:
                raw = md.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                skipped += 1
                continue
            if len(raw.strip()) < 60:
                skipped += 1
                continue
            title = _parse_title(raw, md.stem)
            body = _strip_frontmatter(raw)
            section = top.name
            by_top[section] = by_top.get(section, 0) + 1
            out_path = mirror / Path(rel)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            url = _github_blob_url(rel)
            fm = (
                "---\n"
                f'title: "{title.replace(chr(34), "")[:120]}"\n'
                f"source_id: ai_wiki\n"
                f'source_name: "AI驯龙笔记 ai_wiki"\n'
                f"url: {url}\n"
                f"kind: wiki\n"
                f"role: engineering_supplement\n"
                f"section: {section}\n"
                f"ingested_at: {today}\n"
                f'updated_at: "{now}"\n'
                f"depth: wiki_full\n"
                f"trust_level: secondary\n"
                f"quality_score: 72\n"
                f"tags: [AI, ai_wiki, engineering, {section[:40]}]\n"
                f"repo: charliedream1/ai_wiki\n"
                "---\n\n"
            )
            header = (
                f"# {title}\n\n"
                f"**角色**：工程补充（主干请优先 open-csai-wiki）\n\n"
                f"**来源**：[ai_wiki](https://github.com/charliedream1/ai_wiki) · "
                f"[原文]({url})\n\n"
                f"**目录**：{section}\n\n"
                "---\n\n"
            )
            out_path.write_text(fm + header + body, encoding="utf-8")
            written += 1

    index_lines = [
        "---",
        'title: "ai_wiki 工程补充镜像索引"',
        "source_id: ai_wiki",
        "depth: wiki_full",
        "role: engineering_supplement",
        "tags: [AI, ai_wiki, index]",
        "---",
        "",
        "# AI 驯龙笔记 · 工程补充（本地镜像）",
        "",
        f"同步时间：{now}",
        f"白名单前缀：{', '.join(sorted(prefixes))}",
        f"页数：{written}",
        "",
        "上游：[charliedream1/ai_wiki](https://github.com/charliedream1/ai_wiki)",
        "定位：工程实践 / 资源索引；**体系化理论以 open-csai-wiki 为主干**。",
        "",
        "## 分目录统计",
        "",
    ]
    for k in sorted(by_top.keys()):
        index_lines.append(f"- `{k}`：{by_top[k]} 篇")
    # 避免被 indexer 跳过名 00_index：用 README 风格名称仍可能跳过 index.md
    (mirror / "_mirror_stats.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")

    return {
        "ok": True,
        "written": written,
        "skipped": skipped,
        "prefixes": sorted(prefixes),
        "by_section": by_top,
        "mirror": str(mirror),
        "tops_scanned": [t.name for t in tops],
    }


def sync_ai_wiki(
    *,
    pull: bool = True,
    refresh_index: bool = True,
) -> Dict[str, Any]:
    if not _enabled():
        return {"ok": False, "error": "AI_WIKI_ENABLED=0，已跳过"}

    clone_res = ensure_clone(force_pull=pull)
    if not clone_res.get("ok"):
        return {"ok": False, "stage": "clone", **clone_res}

    mirror_res = mirror_docs(clean=True)
    if not mirror_res.get("ok"):
        return {"ok": False, "stage": "mirror", **mirror_res}

    index_info: Dict[str, Any] = {}
    if refresh_index:
        try:
            from services.kb_local_search import build_chunk_index

            chunks = build_chunk_index(force=True)
            hit = sum(
                1
                for c in chunks
                if "06_ai_wiki" in str(getattr(c, "rel", "") or "")
                or getattr(c, "source_id", "") == "ai_wiki"
            )
            index_info = {"chunks_total": len(chunks), "ai_wiki_chunks": hit}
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
        "branch": _branch(),
        "prefixes": _prefixes(),
        "clone_exists": (p["clone"] / ".git").is_dir(),
        "clone_path": str(p["clone"]),
        "mirror_path": str(mirror),
        "mirror_pages": n,
        "role": "engineering_supplement",
    }
