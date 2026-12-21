# -*- coding: utf-8 -*-
"""将 workspace/zsk 文档写入 SQLite（FTS5）索引，供管理端与检索使用。

默认库：workspace/kb_docs.db
表：
  docs(id, path, title, section, category, mtime, chars, ingested_at)
  docs_fts(title, body, path) — FTS5 全文
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".feedback",
        ".monitor_state",
        ".translate_cache",
        ".eval",
        "__pycache__",
        "node_modules",
        "kb_chroma",
        "outputs",
    }
)
_SKIP_NAMES = frozenset(
    {
        "00_index.md",
        "index.md",
        "ingest_log.md",
        "lint-report.md",
        "log.md",
        "readme.md",
    }
)
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.S)
_TITLE_RE = re.compile(r"(?m)^title:\s*(.+)$")
_CAT_RE = re.compile(r"(?m)^category:\s*(.+)$")
_INGEST_RE = re.compile(r"(?m)^ingested_at:\s*(\d{4}-\d{2}-\d{2})")


def _project_root() -> Path:
    try:
        from config import ROOT

        return Path(ROOT)
    except Exception:
        return Path(__file__).resolve().parent.parent


def _zsk_root() -> Path:
    try:
        from config import KB_DOCS_DIR

        return Path(KB_DOCS_DIR)
    except Exception:
        return _project_root() / "workspace" / "zsk"


def _db_path() -> Path:
    env = (os.getenv("AGENT_KB_DOCS_DB") or "").strip()
    if env:
        return Path(env)
    try:
        from config import WORKSPACE

        return Path(WORKSPACE) / "kb_docs.db"
    except Exception:
        return _project_root() / "workspace" / "kb_docs.db"


def _conn() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=60)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    with _conn() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS docs (
                id TEXT PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL DEFAULT '',
                section TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT '',
                mtime REAL NOT NULL DEFAULT 0,
                chars INTEGER NOT NULL DEFAULT 0,
                ingested_at TEXT NOT NULL DEFAULT '',
                updated_ts INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_docs_section ON docs(section);
            CREATE INDEX IF NOT EXISTS idx_docs_mtime ON docs(mtime);
            """
        )
        try:
            con.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
                    title, body, path,
                    tokenize='unicode61'
                );
                """
            )
        except sqlite3.OperationalError:
            # 无 FTS5 时建普通表兜底
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS docs_fts (
                    path TEXT PRIMARY KEY,
                    title TEXT,
                    body TEXT
                );
                """
            )
        con.commit()


def _parse_md(text: str) -> Tuple[str, str, str, str]:
    title = ""
    category = ""
    ingested = ""
    body = text
    m = _FRONTMATTER_RE.match(text or "")
    if m:
        fm = m.group(1)
        tm = _TITLE_RE.search(fm)
        if tm:
            title = tm.group(1).strip().strip('"').strip("'")
        cm = _CAT_RE.search(fm)
        if cm:
            category = cm.group(1).strip().strip('"').strip("'")
        im = _INGEST_RE.search(fm)
        if im:
            ingested = im.group(1)
        body = text[m.end() :]
    if not title:
        for line in body.splitlines():
            s = line.strip()
            if s.startswith("#"):
                title = s.lstrip("#").strip()
                break
    return title, category, ingested, body


def _iter_files(roots: Iterable[Path]) -> List[Path]:
    out: List[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix.lower() not in {".md", ".markdown", ".txt"}:
                continue
            if p.name.lower() in _SKIP_NAMES or p.name.startswith("~$"):
                continue
            if any(part in _SKIP_DIRS for part in p.parts):
                continue
            out.append(p)
    return out


def _doc_id(rel: str) -> str:
    return hashlib.md5(rel.encode("utf-8"), usedforsecurity=False).hexdigest()


def _rel_under_zsk(path: Path, zsk: Path) -> str:
    try:
        return path.resolve().relative_to(zsk.resolve()).as_posix()
    except Exception:
        return path.as_posix()


def _section_of(rel: str) -> str:
    parts = rel.split("/")
    if not parts:
        return ""
    if parts[0] == "wiki" and len(parts) > 1:
        return parts[1]
    return parts[0]


def rebuild_index(
    *,
    roots: Optional[List[Path]] = None,
    clear: bool = True,
) -> Dict[str, Any]:
    """全量重建 zsk 文档 SQLite 索引。"""
    init_db()
    zsk = _zsk_root()
    if roots is None:
        roots = [zsk / "wiki"]
        if (zsk / "AI").is_dir():
            roots.append(zsk / "AI")
        if (zsk / "API_MCP").is_dir():
            roots.append(zsk / "API_MCP")
    files = _iter_files(roots)
    now = int(time.time())
    inserted = 0
    skipped = 0
    errors: List[str] = []

    with _conn() as con:
        if clear:
            con.execute("DELETE FROM docs")
            try:
                con.execute("DROP TABLE IF EXISTS docs_fts")
            except Exception:
                pass
            try:
                con.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
                        title, body, path,
                        tokenize='unicode61'
                    );
                    """
                )
            except sqlite3.OperationalError:
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS docs_fts (
                        path TEXT PRIMARY KEY,
                        title TEXT,
                        body TEXT
                    );
                    """
                )
        for p in files:
            try:
                raw = p.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                errors.append(f"{p}: {e}")
                skipped += 1
                continue
            title, category, ingested, body = _parse_md(raw)
            if not title:
                title = p.stem
            rel = _rel_under_zsk(p, zsk)
            did = _doc_id(rel)
            st = p.stat()
            con.execute(
                """
                INSERT OR REPLACE INTO docs(
                    id, path, title, section, category, mtime, chars, ingested_at, updated_ts
                ) VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    did,
                    rel,
                    title[:300],
                    _section_of(rel),
                    category[:120],
                    float(st.st_mtime),
                    len(body),
                    ingested,
                    now,
                ),
            )
            # FTS
            try:
                con.execute("DELETE FROM docs_fts WHERE path=?", (rel,))
            except Exception:
                pass
            try:
                con.execute(
                    "INSERT INTO docs_fts(path, title, body) VALUES (?,?,?)",
                    (rel, title[:300], body[:200000]),
                )
            except Exception as e:
                errors.append(f"fts:{rel}:{e}")
            inserted += 1
        con.commit()
        total = con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]

    return {
        "ok": True,
        "db": str(_db_path()),
        "roots": [str(r) for r in roots],
        "files": len(files),
        "inserted": inserted,
        "skipped": skipped,
        "total": int(total),
        "errors": errors[:20],
        "error_count": len(errors),
        "ts": datetime.now(timezone.utc).isoformat(),
    }


def search(query: str, *, limit: int = 20) -> Dict[str, Any]:
    """FTS 检索；失败时回落 LIKE。"""
    init_db()
    q = (query or "").strip()
    if not q:
        return {"ok": False, "items": [], "error": "空查询"}
    limit = max(1, min(int(limit or 20), 100))
    items: List[Dict[str, Any]] = []
    with _conn() as con:
        rows = []
        mode = "like"
        try:
            # 中文：按连续字串整词 MATCH；英文：空格拆 OR
            parts = [p for p in re.split(r"\s+", q) if p]
            match = " OR ".join(f'"{p}"' for p in parts) if parts else f'"{q}"'
            rows = con.execute(
                """
                SELECT d.path, d.title, d.section, d.category, d.chars, d.ingested_at,
                       snippet(docs_fts, 1, '【', '】', '…', 24) AS snip
                FROM docs_fts
                JOIN docs d ON d.path = docs_fts.path
                WHERE docs_fts MATCH ?
                LIMIT ?
                """,
                (match, limit),
            ).fetchall()
            mode = "fts5"
        except Exception:
            rows = []
        if not rows:
            like = f"%{q}%"
            rows = con.execute(
                """
                SELECT d.path, d.title, d.section, d.category, d.chars, d.ingested_at, '' AS snip
                FROM docs d
                LEFT JOIN docs_fts f ON f.path = d.path
                WHERE d.title LIKE ? OR d.path LIKE ? OR IFNULL(f.body,'') LIKE ?
                ORDER BY d.mtime DESC
                LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
            mode = "like"
        for r in rows:
            items.append(
                {
                    "path": r["path"],
                    "title": r["title"],
                    "section": r["section"],
                    "category": r["category"],
                    "chars": r["chars"],
                    "ingested_at": r["ingested_at"],
                    "snippet": r["snip"] or "",
                }
            )
    return {"ok": True, "mode": mode, "query": q, "count": len(items), "items": items}


def stats() -> Dict[str, Any]:
    init_db()
    with _conn() as con:
        total = con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        sections = con.execute(
            "SELECT section, COUNT(*) c FROM docs GROUP BY section ORDER BY c DESC"
        ).fetchall()
    return {
        "ok": True,
        "db": str(_db_path()),
        "total": int(total),
        "sections": [{"section": r["section"] or "(root)", "count": int(r["c"])} for r in sections],
    }
