"""知识库入库流水线：文档评估、修复、切块、向量化与索引。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from vendor.aspose_docx_processor import ensure_aspose_installed
from vendor.kb_doc_assessor import AssessResult, assess_file
from vendor.kb_doc_fixer import FixResult, fix_text
from vendor.kb_vector_store import (
    delete_ids,
    get_or_create_collection,
    list_all_metadatas,
    upsert_texts,
)
from vendor.kb_embeddings import build_embed_client, embed_texts
from vendor.text_format import truncate_preserving_readability

logger = logging.getLogger(__name__)

KB_CATALOG_STATE_REL = "workspace/kb_catalog_state.json"

# 默认入库：专栏 wiki + 课程文档 + 本站 API / MCP 说明（可分桶检索）
# 实训机常见只有 wiki/；AI、API_MCP 若存在一并扫入。
DEFAULT_KB_ROOTS: Tuple[str, ...] = (
    "workspace/zsk/wiki",
    "workspace/zsk/AI",
    "workspace/zsk/API_MCP",
)

_TEXT_EXTS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".http",
        ".graphql",
        ".ts",
        ".js",
        ".mjs",
        ".cjs",
        ".py",
        ".sh",
        ".csv",
    }
)


@dataclass(frozen=True)
class IngestFileRow:
    source_path: str
    ext: str
    status: str  # processable|needs_fix|rejected
    tags: List[str]
    fix_actions: List[str]
    text_chars: int
    text_hash: str
    elapsed_ms: int
    ts: int


def _extract_docx_text_aspose(path: Path) -> str:
    # 知识库入库：优先 Aspose（更稳），若当前环境未装则回退 python-docx 抽取文本。
    try:
        ensure_aspose_installed()
        import aspose.words as aw  # type: ignore

        doc = aw.Document(str(path))
        t = doc.get_text() or ""
        t = t.replace("\r", "").replace("\x07", " ")
        return t.strip()
    except Exception:
        from vendor.office_extract import extract_docx_text  # noqa: PLC0415

        raw = path.read_bytes()
        return extract_docx_text(raw)


_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        ".feedback",
        ".monitor_state",
        ".translate_cache",
        ".eval",
        "__pycache__",
        "node_modules",
        "kb_chroma",
    }
)


def scan_ai_folder(root: Path) -> List[Path]:
    root = Path(root)
    if not root.exists():
        return []
    files: List[Path] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if p.name.startswith("~$"):
            continue
        if any(part in _SKIP_DIR_NAMES for part in p.parts):
            continue
        # 跳过纯索引/日志元文件，避免污染检索
        if p.name.lower() in {
            "00_index.md",
            "index.md",
            "ingest_log.md",
            "lint-report.md",
            "log.md",
            "readme.md",
        }:
            continue
        files.append(p)
    return files


def kb_bucket_for_path(path: Path, project_root: Path) -> str:
    """向量库分桶：wiki / api_mcp / ai_course，供问答时按意图过滤。"""
    try:
        rel = path.resolve().relative_to(project_root.resolve())
    except ValueError:
        rel = path
    parts_l = [str(p).lower() for p in Path(rel).parts]
    if "api_mcp" in parts_l:
        return "api_mcp"
    if "wiki" in parts_l:
        return "wiki"
    return "ai_course"


def chunk_stable_id(path: Path, text_hash: str, chunk_index: int) -> str:
    sig = hashlib.md5(str(path.resolve()).encode("utf-8"), usedforsecurity=False).hexdigest()[:16]
    return f"{sig}:{text_hash}:{chunk_index}"


def purge_stale_kb_chunks(collection: Any) -> int:
    """删除 source_path 对应文件已不存在的向量切块（如重命名/删除文档后残留）。"""
    stale: List[str] = []
    for cid, meta in list_all_metadatas(collection):
        sp = str((meta or {}).get("source_path") or "").strip()
        if not sp:
            continue
        if not Path(sp).is_file():
            stale.append(cid)
    if not stale:
        return 0
    return delete_ids(collection, stale)


def assess_and_fix_one(path: Path) -> Tuple[AssessResult, FixResult]:
    ext = path.suffix.lower()
    if ext == ".docx":
        raw = _extract_docx_text_aspose(path)
    elif ext in _TEXT_EXTS:
        raw = path.read_text(encoding="utf-8", errors="replace")
    else:
        raw = ""
    assessed = assess_file(path, extracted_text=raw)
    fixed = fix_text(assessed.text)
    return assessed, fixed


def chunk_text(text: str, *, max_chars: int = 1100, overlap: int = 160) -> List[str]:
    """
    简单分块：优先按段落分割，段落过长则再按可读性截断。
    """
    t = (text or "").strip()
    if not t:
        return []
    paras = [p.strip() for p in t.split("\n\n") if p.strip()] or [t]
    chunks: List[str] = []
    buf: List[str] = []
    cur = 0
    for p in paras:
        if len(p) > max_chars:
            # flush buffer
            if buf:
                chunks.append("\n\n".join(buf).strip())
                buf, cur = [], 0
            # split long para (保证每轮都前进，避免死循环/爆内存)
            step = max(1, int(max_chars) - max(0, int(overlap)))
            s = p.strip()
            pos = 0
            n = len(s)
            while pos < n:
                window = s[pos : pos + max_chars]
                if len(window) <= max_chars:
                    head = window
                else:
                    head = truncate_preserving_readability(window, max_chars)
                    # 兜底：若截断函数返回空/不前进，强制切片推进
                    if not head:
                        head = window[:max_chars]
                chunks.append(head.strip())
                if pos + max_chars >= n:
                    break
                pos += step
            continue
        if cur + len(p) + 2 > max_chars and buf:
            chunks.append("\n\n".join(buf).strip())
            buf = [p]
            cur = len(p)
        else:
            buf.append(p)
            cur += len(p) + 2
    if buf:
        chunks.append("\n\n".join(buf).strip())

    # 注意：不要在这里把“上一块尾巴”再拼接进下一块，否则会导致文本膨胀并触发内存问题。
    return chunks


def write_ingest_report_jsonl(rows: List[IngestFileRow], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r.__dict__, ensure_ascii=False) + "\n")


def assess_folder_and_write_report(
    *,
    root: Path,
    report_path: Path,
) -> Dict[str, int]:
    files = scan_ai_folder(root)
    rows: List[IngestFileRow] = []
    counts = {"total": 0, "processable": 0, "needs_fix": 0, "rejected": 0}
    for p in files:
        t0 = time.time()
        counts["total"] += 1
        ext = p.suffix.lower().lstrip(".")
        fix_actions: List[str] = []
        tags: List[str] = []
        status = "rejected"
        text_hash = ""
        text_chars = 0
        try:
            assessed, fixed = assess_and_fix_one(p)
            status = assessed.status
            tags = assessed.tags
            fix_actions = fixed.actions
            text_hash = assessed.text_hash
            text_chars = len(fixed.text or "")
        except Exception as e:
            status = "rejected"
            tags = ["exception"]
            fix_actions = [str(e)]
        counts[status] = counts.get(status, 0) + 1
        rows.append(
            IngestFileRow(
                source_path=str(p),
                ext=ext,
                status=status,
                tags=tags,
                fix_actions=fix_actions,
                text_chars=text_chars,
                text_hash=text_hash,
                elapsed_ms=int((time.time() - t0) * 1000),
                ts=int(time.time()),
            )
        )
    write_ingest_report_jsonl(rows, report_path)
    return counts


def assess_roots_and_write_report(
    *,
    roots: List[Path],
    report_path: Path,
) -> Dict[str, int]:
    """多目录扫描并写入同一份 ingest_report（每文件一行）。"""
    rows: List[IngestFileRow] = []
    counts = {"total": 0, "processable": 0, "needs_fix": 0, "rejected": 0}
    for root in roots:
        for p in scan_ai_folder(root):
            t0 = time.time()
            counts["total"] += 1
            ext = p.suffix.lower().lstrip(".")
            fix_actions: List[str] = []
            tags: List[str] = []
            status = "rejected"
            text_hash = ""
            text_chars = 0
            try:
                assessed, fixed = assess_and_fix_one(p)
                status = assessed.status
                tags = assessed.tags
                fix_actions = fixed.actions
                text_hash = assessed.text_hash
                text_chars = len(fixed.text or "")
            except Exception as e:
                status = "rejected"
                tags = ["exception"]
                fix_actions = [str(e)]
            counts[status] = counts.get(status, 0) + 1
            rows.append(
                IngestFileRow(
                    source_path=str(p),
                    ext=ext,
                    status=status,
                    tags=tags,
                    fix_actions=fix_actions,
                    text_chars=text_chars,
                    text_hash=text_hash,
                    elapsed_ms=int((time.time() - t0) * 1000),
                    ts=int(time.time()),
                )
            )
    write_ingest_report_jsonl(rows, report_path)
    return counts


def resolve_kb_root_paths(project_root: Path, roots_spec: Optional[List[str]] = None) -> List[Path]:
    """解析知识库扫描目录（默认 zsk/wiki，以及存在的 AI / API_MCP）。"""
    project_root = Path(project_root).resolve()
    if roots_spec:
        return [project_root / str(r).strip() for r in roots_spec if str(r).strip()]
    out: List[Path] = []
    for r in DEFAULT_KB_ROOTS:
        p = project_root / r
        if p.is_dir():
            out.append(p)
    # 兜底：若默认子目录都没有，则扫整个 zsk（跳过缓存/反馈）
    if not out:
        zsk = project_root / "workspace" / "zsk"
        if zsk.is_dir():
            out.append(zsk)
    return out


def build_catalog_snapshot(project_root: Path, root_paths: List[Path]) -> Dict[str, Any]:
    """扫描目录生成目录指纹（相对路径 + mtime + size），用于检测增删改。"""
    project_root = Path(project_root).resolve()
    entries: Dict[str, Dict[str, int]] = {}
    for root in root_paths:
        if not root.exists():
            continue
        for p in scan_ai_folder(root):
            try:
                rel = p.resolve().relative_to(project_root).as_posix()
            except ValueError:
                rel = str(p.resolve())
            st = p.stat()
            entries[rel] = {"mtime_ns": int(st.st_mtime_ns), "size": int(st.st_size)}
    payload = json.dumps(entries, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return {
        "digest": digest,
        "file_count": len(entries),
        "entries": entries,
        "roots": [str(r) for r in root_paths],
        "ts": int(time.time()),
    }


def _catalog_state_path(project_root: Path) -> Path:
    return Path(project_root) / KB_CATALOG_STATE_REL


def kb_catalog_has_changes(project_root: Path, root_paths: Optional[List[str]] = None) -> bool:
    """与上次入库快照对比，判断知识库目录是否有新增/删除/修改。"""
    project_root = Path(project_root).resolve()
    roots = resolve_kb_root_paths(project_root, root_paths)
    snap = build_catalog_snapshot(project_root, roots)
    state_path = _catalog_state_path(project_root)
    if not state_path.is_file():
        return snap["file_count"] > 0
    try:
        prev = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return True
    return prev.get("digest") != snap["digest"]


def save_catalog_snapshot(project_root: Path, snapshot: Dict[str, Any]) -> None:
    path = _catalog_state_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")


def run_kb_ingest(
    project_root: Path,
    *,
    roots_spec: Optional[List[str]] = None,
    chunk_size: int = 1100,
    overlap: int = 160,
    top_n: int = 999999,
    report_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """扫描目录、评估修复、向量化并写入 Chroma（供 API 与启动自动同步共用）。"""
    project_root = Path(project_root).resolve()
    root_paths = resolve_kb_root_paths(project_root, roots_spec)
    report_path = report_path or (project_root / "workspace" / "reports" / "ingest_report.jsonl")
    counts = assess_roots_and_write_report(roots=root_paths, report_path=report_path)

    col = get_or_create_collection()
    deleted = purge_stale_kb_chunks(col)
    if deleted:
        logger.info("已清理失效知识库切块 %s 条（源文件已删除或重命名）", deleted)
    client, model = build_embed_client()

    files: List[Path] = []
    for rp in root_paths:
        files.extend(scan_ai_folder(rp))
    files = files[: max(0, int(top_n))]

    ids: List[str] = []
    texts: List[str] = []
    metas: List[Dict[str, Any]] = []
    for p in files:
        assessed, fixed = assess_and_fix_one(p)
        if assessed.status == "rejected":
            continue
        chunks = chunk_text(fixed.text, max_chars=chunk_size, overlap=overlap)
        bucket = kb_bucket_for_path(p, project_root)
        for i, ch in enumerate(chunks):
            cid = chunk_stable_id(p, assessed.text_hash, i)
            ids.append(cid)
            texts.append(ch)
            metas.append(
                {
                    "source_path": str(p),
                    "chunk_id": i,
                    "ext": p.suffix.lower() or "",
                    "tags": ",".join(assessed.tags),
                    "kb_bucket": bucket,
                    "title": p.stem or "",
                }
            )

    # 分批向量化 + 写入，避免上万切块一次占满内存 / 长请求中断
    upsert_batch = int(os.getenv("KB_INGEST_UPSERT_BATCH") or 256)
    upsert_batch = max(32, min(1000, upsert_batch))
    upserted = 0
    for i in range(0, len(ids), upsert_batch):
        sl = slice(i, i + upsert_batch)
        part_ids = ids[sl]
        part_texts = texts[sl]
        part_metas = metas[sl]
        embs = embed_texts(client, part_texts, model=model)
        upsert_texts(
            col,
            ids=part_ids,
            texts=part_texts,
            metadatas=part_metas,
            embeddings=embs,
        )
        upserted += len(part_ids)
        logger.info("kb ingest progress chunks %s/%s", upserted, len(ids))

    snapshot = build_catalog_snapshot(project_root, root_paths)
    save_catalog_snapshot(project_root, snapshot)

    return {
        "success": True,
        "roots": [str(x) for x in root_paths],
        "counts": counts,
        "upserted_chunks": upserted,
        "files_scanned": len(files),
        "deleted_stale_chunks": deleted,
        "kb_dir": "workspace/kb_chroma",
        "embed_model": model,
        "report_path": str(report_path),
        "catalog_file_count": snapshot["file_count"],
    }


def auto_sync_kb_on_startup(project_root: Path) -> Optional[Dict[str, Any]]:
    """
    项目启动时调用：检查默认知识库目录是否有文档增删改，有则自动入库。
    可通过环境变量 KB_AUTO_SYNC=0 关闭。
    """
    if os.getenv("KB_AUTO_SYNC", "1").strip().lower() in ("0", "false", "no", "off"):
        logger.info("知识库自动更新已关闭（KB_AUTO_SYNC=0）")
        return None

    project_root = Path(project_root).resolve()
    roots = resolve_kb_root_paths(project_root, None)
    existing_roots = [r for r in roots if r.exists()]
    if not existing_roots:
        logger.info("知识库目录不存在，跳过自动更新：%s", ", ".join(str(r) for r in roots))
        return None

    if not kb_catalog_has_changes(project_root, None):
        logger.info("知识库目录无变更，跳过自动更新（%s）", ", ".join(str(r) for r in roots))
        return None

    logger.info("检测到知识库文档变更，开始自动入库…")
    try:
        result = run_kb_ingest(project_root)
        logger.info(
            "知识库自动更新完成：文件 %s 个，入库 chunks %s（模型 %s）",
            result.get("counts", {}).get("total", 0),
            result.get("upserted_chunks", 0),
            result.get("embed_model", ""),
        )
        return result
    except Exception:
        logger.exception("知识库自动更新失败")
        raise
