"""图片数据集制作服务（内嵌 vendor，独立部署）。"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import DOWNLOAD_DIR, UPLOAD_DIR, WORKSPACE

logger = logging.getLogger(__name__)

AGENT_USER_ID = 1
SECRET = "yunzhan-agent-dataset"
DATASET_DIR = WORKSPACE / "datasets"
DATASET_DIR.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()
_local_tasks: Dict[str, Dict[str, Any]] = {}


def get_config() -> dict:
    try:
        from vendor.dataset_query import get_dataset_max_count, get_dataset_max_queries

        return {
            "ok": True,
            "max_count": get_dataset_max_count(),
            "max_queries": get_dataset_max_queries(),
            "query_separators": ",，;；|/、换行",
            "clean_mode": "local",
            "clean_note": "默认本地去重/尺寸/去广告，不调用多模态（省成本）。设 DATASET_USE_MM=1 可开启。",
            "mm_models": [
                {"value": "off", "label": "本地清洗（默认，无多模态费用）"},
                {"value": "qwen3.6-flash", "label": "可选：qwen3.6-flash"},
                {"value": "qwen3.6-plus", "label": "可选：qwen3.6-plus"},
            ],
        }
    except Exception as e:
        return {
            "ok": True,
            "max_count": 2000,
            "max_queries": 20,
            "query_separators": ",，;；|/、换行",
            "clean_mode": "local",
            "mm_models": [{"value": "off", "label": "本地清洗（默认）"}],
            "warning": str(e),
        }


def _parse_queries(text: str) -> List[str]:
    from vendor.dataset_query import parse_dataset_queries

    return parse_dataset_queries(text)


def _clamp_count(n: int) -> int:
    from vendor.dataset_query import clamp_dataset_count

    return clamp_dataset_count(n)


def start_scrape_clean(
    *,
    query: str,
    count: int = 50,
    min_width: int = 256,
    min_height: int = 256,
    mm_model: str = "off",
    name: str = "",
) -> str:
    from vendor.dataset_maker_service import start_scrape_clean_job
    from tools.file_utils import dataset_zip_stem

    queries = _parse_queries(query)
    if not queries:
        raise ValueError("请输入有效关键词")
    count = _clamp_count(count)
    out_name = dataset_zip_stem(queries, name=name)
    upload = UPLOAD_DIR / "dataset_jobs"
    upload.mkdir(parents=True, exist_ok=True)
    download = DOWNLOAD_DIR
    download.mkdir(parents=True, exist_ok=True)

    m = (mm_model or "off").strip()
    if m.lower() in ("off", "none", "local", "0", "false", ""):
        m = "off"

    return start_scrape_clean_job(
        user_id=AGENT_USER_ID,
        upload_folder=upload,
        download_folder=download,
        secret_key=SECRET,
        queries=queries,
        count=count,
        min_w=int(min_width),
        min_h=int(min_height),
        mm_model=m,
        name=out_name,
    )


def get_progress(task_id: str) -> Optional[dict]:
    from vendor.dataset_maker_service import get_task_progress

    snap = get_task_progress(task_id)
    if snap:
        return {"ok": True, "task_id": task_id, **snap}
    with _lock:
        t = _local_tasks.get(task_id)
        if not t:
            return None
        return {"ok": True, "task_id": task_id, **{k: v for k, v in t.items() if k != "zip_bytes"}}


def get_active_task() -> Optional[dict]:
    try:
        from vendor.dataset_maker_service import get_user_active_task_info

        info = get_user_active_task_info(AGENT_USER_ID)
        if info:
            return {"ok": True, "active": True, **info}
    except Exception:
        pass
    with _lock:
        for tid, t in _local_tasks.items():
            if t.get("status") == "running":
                return {"ok": True, "active": True, "task_id": tid, **t}
    return {"ok": True, "active": False}


def peek_result(task_id: str) -> Optional[dict]:
    from vendor.dataset_maker_service import peek_task_result

    meta = peek_task_result(task_id, AGENT_USER_ID)
    if meta:
        return meta
    with _lock:
        t = _local_tasks.get(task_id)
        if not t or t.get("status") != "done":
            return None
        return {
            "delivery": t.get("delivery", "inline"),
            "download_name": t.get("download_name"),
            "size_bytes": t.get("size_bytes", 0),
            "zip_bytes": t.get("zip_bytes"),
            "zip_path": t.get("zip_path"),
        }


def pop_inline_result(task_id: str) -> Optional[dict]:
    from vendor.dataset_maker_service import pop_inline_task_result

    meta = pop_inline_task_result(task_id, AGENT_USER_ID)
    if meta:
        return meta
    with _lock:
        t = _local_tasks.get(task_id)
        if not t or t.get("status") != "done":
            return None
        if t.get("delivery") == "file" and t.get("zip_path"):
            path = Path(t["zip_path"])
            if path.is_file():
                return {
                    "delivery": "file",
                    "zip_path": str(path),
                    "download_name": t.get("download_name") or path.name,
                    "size_bytes": path.stat().st_size,
                }
        data = t.get("zip_bytes") or b""
        name = t.get("download_name") or "dataset.zip"
        _local_tasks.pop(task_id, None)
        return {
            "delivery": "inline",
            "zip_bytes": data,
            "download_name": name,
            "size_bytes": len(data),
        }


def open_link_file(task_id: str, token: str = "") -> Optional[Tuple[Path, str]]:
    from vendor.dataset_maker_service import open_task_zip_path, peek_task_result

    meta = peek_task_result(task_id, AGENT_USER_ID)
    if not meta or meta.get("delivery") != "link":
        return None
    path = open_task_zip_path(
        task_id, AGENT_USER_ID, token or meta.get("download_token") or "", SECRET
    )
    if path and path.is_file():
        return path, meta.get("download_name") or path.name
    zp = Path(meta.get("zip_path") or "")
    if zp.is_file():
        return zp, meta.get("download_name") or zp.name
    return None
