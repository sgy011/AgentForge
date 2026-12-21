# -*- coding: utf-8 -*-
"""知识库质检：短文、缺字段、重复、过期、断链标记。"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)
_META_SKIP = frozenset({"index.md", "00_index.md", "ingest_log.md", "lint-report.md", "log.md"})


def _wiki_root() -> Path:
    try:
        from config import KB_DOCS_DIR

        return Path(KB_DOCS_DIR) / "wiki"
    except Exception:
        return Path(__file__).resolve().parent.parent / "workspace" / "zsk" / "wiki"


def _parse_fm(text: str) -> Dict[str, str]:
    m = _FRONTMATTER_RE.match(text or "")
    meta: Dict[str, str] = {}
    if not m:
        return meta
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta


def lint_wiki(*, stale_days: int = 180) -> Dict[str, Any]:
    root = _wiki_root()
    issues: List[Dict[str, Any]] = []
    stats = {
        "files": 0,
        "thin": 0,
        "missing_fm": 0,
        "dup_url": 0,
        "stale": 0,
        "ok": 0,
    }
    by_url: Dict[str, List[str]] = {}
    cutoff = datetime.now() - timedelta(days=max(1, stale_days))

    if not root.is_dir():
        return {"ok": False, "error": f"wiki 不存在: {root}", "issues": [], "stats": stats}

    for path in root.rglob("*.md"):
        if path.name in _META_SKIP or "logs" in path.parts:
            continue
        stats["files"] += 1
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as e:
            issues.append({"path": str(path), "level": "error", "code": "read_fail", "msg": str(e)})
            continue
        rel = str(path)
        try:
            from config import ROOT

            rel = str(path.relative_to(ROOT)).replace("\\", "/")
        except Exception:
            pass

        fm = _parse_fm(text)
        if not fm:
            stats["missing_fm"] += 1
            issues.append(
                {
                    "path": rel,
                    "level": "warn",
                    "code": "missing_frontmatter",
                    "msg": "缺少 YAML frontmatter",
                }
            )

        body = _FRONTMATTER_RE.sub("", text, count=1) if fm else text
        abstract_m = re.search(r"##\s*核心摘要\s*\n([\s\S]*?)(?=\n## |\Z)", body)
        abstract = (abstract_m.group(1) if abstract_m else body).strip()
        depth = (fm.get("depth") or "").strip()
        if len(abstract) < 200 or depth == "thin":
            stats["thin"] += 1
            issues.append(
                {
                    "path": rel,
                    "level": "warn",
                    "code": "thin_content",
                    "msg": f"摘要过短({len(abstract)}字)，建议浓缩或重抓",
                }
            )

        url = (fm.get("url") or "").strip()
        if url:
            by_url.setdefault(url.lower(), []).append(rel)

        # 时效
        ingested = (fm.get("ingested_at") or fm.get("updated_at") or "")[:10]
        try:
            if ingested and datetime.strptime(ingested, "%Y-%m-%d") < cutoff:
                stats["stale"] += 1
                issues.append(
                    {
                        "path": rel,
                        "level": "info",
                        "code": "stale",
                        "msg": f"摄入日期 {ingested} 超过 {stale_days} 天",
                    }
                )
        except ValueError:
            pass

        if not any(i["path"] == rel for i in issues):
            stats["ok"] += 1

    for url, paths in by_url.items():
        if len(paths) > 1:
            stats["dup_url"] += len(paths) - 1
            issues.append(
                {
                    "path": paths[0],
                    "level": "warn",
                    "code": "dup_url",
                    "msg": f"URL 重复 {len(paths)} 次: {url}",
                    "peers": paths,
                }
            )

    # 写报告
    report_path = root / "logs" / "lint-report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 知识库质检报告",
        "",
        f"> 生成于 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        f"- 文件数：{stats['files']}",
        f"- 合格：{stats['ok']}",
        f"- 缺 frontmatter：{stats['missing_fm']}",
        f"- 内容过薄：{stats['thin']}",
        f"- URL 重复：{stats['dup_url']}",
        f"- 过期标记：{stats['stale']}",
        "",
        "## 问题明细",
        "",
    ]
    for it in issues[:200]:
        lines.append(
            f"- **{it['level']}** `{it['code']}` {it['path']} — {it['msg']}"
        )
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return {
        "ok": True,
        "stats": stats,
        "issue_count": len(issues),
        "issues": issues[:100],
        "report_path": str(report_path).replace("\\", "/"),
    }
