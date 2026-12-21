# -*- coding: utf-8 -*-
"""
知识库自我迭代：用户反馈 + LLM 浓缩要点卡 + 简易金标评测。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)


def _zsk_root() -> Path:
    try:
        from config import KB_DOCS_DIR

        return Path(KB_DOCS_DIR)
    except Exception:
        return Path(__file__).resolve().parent.parent / "workspace" / "zsk"


def _feedback_path() -> Path:
    p = _zsk_root() / ".feedback"
    p.mkdir(parents=True, exist_ok=True)
    return p / "feedback.jsonl"


def _audit_path() -> Path:
    p = _zsk_root() / "wiki" / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p / "condense_audit.md"


def _gold_path() -> Path:
    p = _zsk_root() / ".eval"
    p.mkdir(parents=True, exist_ok=True)
    g = p / "gold_qa.json"
    if not g.is_file():
        sample = [
            {
                "question": "Flash-dLLM KV Caching",
                "expect_path_substr": "Flash-dLLM",
            },
            {
                "question": "AlphaGenome Atlas DNA",
                "expect_path_substr": "AlphaGenome",
            },
            {
                "question": "tokenizers v1 encode decode",
                "expect_path_substr": "tokenizers_v1",
            },
        ]
        g.write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding="utf-8")
    return g


def record_feedback(
    *,
    question: str,
    useful: bool,
    source_path: str = "",
    note: str = "",
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "question": (question or "").strip()[:500],
        "useful": bool(useful),
        "source_path": (source_path or "").strip()[:400],
        "note": (note or "").strip()[:2000],
        "user_id": user_id,
    }
    path = _feedback_path()
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"ok": True, "saved": row, "path": str(path).replace("\\", "/")}


def list_feedback(*, limit: int = 50) -> Dict[str, Any]:
    path = _feedback_path()
    if not path.is_file():
        return {"ok": True, "items": [], "count": 0}
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    items = []
    for line in reversed(lines[-max(1, limit) :]):
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return {"ok": True, "items": items, "count": len(items)}


def _llm_condense(title: str, abstract: str, url: str) -> str:
    from openai import OpenAI
    from config import DASHSCOPE_API_KEY, LLM_BASE_URL, LLM_MODEL, LLM_TEMPERATURE, LLM_TIMEOUT

    key = (DASHSCOPE_API_KEY or "").strip()
    if not key:
        raise RuntimeError("未配置大模型 Key，无法浓缩")
    client = OpenAI(api_key=key, base_url=LLM_BASE_URL, timeout=LLM_TIMEOUT)
    try:
        from vendor.openai_compat import instrument_openai_client

        instrument_openai_client(client, source="kb_iterate")
    except Exception:
        pass
    prompt = f"""请根据下列论文/文章摘要，用中文写「专业知识要点卡」（Markdown）：
要求：
1. 含四个小节：问题背景、方法贡献、结果影响、局限与适用边界
2. 每节 2～4 句，忠实于摘要，禁止编造未出现的数字/结论
3. 末尾一行：原文：{url}

标题：{title}
摘要：
{abstract[:6000]}
"""
    resp = client.chat.completions.create(
        model=LLM_MODEL,
        messages=[
            {"role": "system", "content": "你是 AI 专业知识库编辑，只做忠实浓缩。"},
            {"role": "user", "content": prompt},
        ],
        temperature=min(float(LLM_TEMPERATURE or 0.3), 0.4),
        max_tokens=1200,
    )
    return (resp.choices[0].message.content or "").strip()


def condense_wiki_page(path: str, *, force: bool = False) -> Dict[str, Any]:
    """对单篇 wiki 生成「浓缩要点（自动）」并写回，审计日志可追溯。"""
    root = _zsk_root()
    p = Path(path)
    if not p.is_file():
        cand = root / path
        if cand.is_file():
            p = cand
        else:
            # 相对 ROOT
            try:
                from config import ROOT

                cand2 = Path(ROOT) / path
                if cand2.is_file():
                    p = cand2
            except Exception:
                pass
    if not p.is_file():
        return {"ok": False, "error": f"文件不存在: {path}"}

    text = p.read_text(encoding="utf-8", errors="ignore")
    if (not force) and "## 浓缩要点（自动）" in text:
        return {"ok": True, "skipped": "already_condensed", "path": str(p)}

    m = _FRONTMATTER_RE.match(text)
    body = text[m.end() :] if m else text
    title_m = re.search(r"^#\s+(.+)$", body, re.M)
    title = title_m.group(1).strip() if title_m else p.stem
    abs_m = re.search(r"##\s*核心摘要\s*\n([\s\S]*?)(?=\n## |\Z)", body)
    abstract = (abs_m.group(1) if abs_m else body).strip()
    url_m = re.search(r"url:\s*(\S+)", text)
    url = (url_m.group(1) if url_m else "").strip()

    if len(abstract) < 80:
        return {"ok": False, "error": "摘要过短，无法浓缩", "path": str(p)}

    try:
        card = _llm_condense(title, abstract, url)
    except Exception as e:
        return {"ok": False, "error": str(e), "path": str(p)}

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    block = (
        f"\n\n## 浓缩要点（自动）\n"
        f"> 生成于 {stamp}；由摘要忠实浓缩，非全文精读。\n\n"
        f"{card}\n"
    )
    # 替换旧浓缩块或追加
    if "## 浓缩要点（自动）" in text:
        text = re.sub(r"\n## 浓缩要点（自动）[\s\S]*?(?=\n## |\Z)", block.rstrip() + "\n", text, count=1)
    else:
        text = text.rstrip() + block
    # 更新 frontmatter depth
    if text.startswith("---"):
        text = re.sub(r"(?m)^depth:\s*\S+", "depth: condensed", text, count=1)
        if "depth:" not in text.split("---", 2)[1]:
            text = text.replace("---\n", "---\ndepth: condensed\n", 1)

    p.write_text(text, encoding="utf-8")
    audit = _audit_path()
    with audit.open("a", encoding="utf-8") as f:
        f.write(f"## [{stamp}] condense\n- 文件：`{p}`\n- 标题：{title}\n- url：{url}\n\n")

    # 使索引缓存失效
    try:
        from services.kb_local_search import build_chunk_index

        build_chunk_index(force=True)
    except Exception:
        pass

    return {
        "ok": True,
        "path": str(p).replace("\\", "/"),
        "title": title,
        "card_chars": len(card),
        "audit": str(audit).replace("\\", "/"),
    }


def condense_thin_pages(*, limit: int = 5, force: bool = False) -> Dict[str, Any]:
    """批量浓缩「过薄」页面（质检 thin_content）。"""
    from services.kb_lint import lint_wiki

    report = lint_wiki()
    thin = [i for i in (report.get("issues") or []) if i.get("code") == "thin_content"]
    done = []
    errors = []
    for it in thin[: max(1, min(int(limit or 5), 20))]:
        path = it.get("path") or ""
        r = condense_wiki_page(path, force=force)
        if r.get("ok") and not r.get("skipped"):
            done.append(r)
        elif r.get("skipped"):
            done.append(r)
        else:
            errors.append(r)
    return {
        "ok": True,
        "candidates": len(thin),
        "condensed": len([d for d in done if not d.get("skipped")]),
        "skipped": len([d for d in done if d.get("skipped")]),
        "errors": errors[:10],
        "results": done,
    }


def eval_gold_qa(
    *,
    top_k: int = 5,
    min_recall: Optional[float] = None,
) -> Dict[str, Any]:
    """金标评测：问题是否命中期望路径子串。

    ``min_recall`` 默认读 ``AGENT_KB_GOLD_MIN_RECALL``（缺省 0.5）。
    低于阈值时 ``ok=False``，供发布门禁阻断。
    """
    from services.kb_local_search import search_local_kb

    if min_recall is None:
        try:
            import os

            min_recall = float(os.environ.get("AGENT_KB_GOLD_MIN_RECALL") or "0.5")
        except ValueError:
            min_recall = 0.5
    min_recall = max(0.0, min(float(min_recall), 1.0))

    gold = json.loads(_gold_path().read_text(encoding="utf-8"))
    rows = []
    hit = 0
    for g in gold:
        q = g.get("question") or ""
        expect = (g.get("expect_path_substr") or "").lower()
        r = search_local_kb(q, top_k=top_k)
        paths = [str(s.get("source_path") or "") for s in (r.get("sources") or [])]
        citations = r.get("citations") or []
        ok = any(expect in p.lower() for p in paths) if expect else bool(paths)
        if ok:
            hit += 1
        rows.append(
            {
                "question": q,
                "expect": expect,
                "ok": ok,
                "top_paths": paths[:3],
                "hits": r.get("hits"),
                "citations": [
                    {
                        "source_path": c.get("source_path"),
                        "chunk_id": c.get("chunk_id"),
                        "score": c.get("score"),
                        "rank": c.get("rank"),
                    }
                    for c in (citations[:3] if isinstance(citations, list) else [])
                ],
            }
        )
    n = len(rows)
    total = n or 1
    recall = round(hit / total, 4)
    passed = (n == 0) or (recall + 1e-9 >= min_recall)
    return {
        "ok": bool(passed),
        "total": n,
        "hit": hit,
        "recall_at_k": recall,
        "min_recall": min_recall,
        "top_k": top_k,
        "cases": rows,
        "gold_path": str(_gold_path()).replace("\\", "/"),
        "gate": "pass" if passed else "fail",
    }
