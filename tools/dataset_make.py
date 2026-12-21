"""智能体工具：图片数据集制作（抓取并清洗）"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Optional

from config import DOWNLOAD_DIR
from services import dataset_service


def make_image_dataset(
    query: str,
    count: int = 50,
    min_width: int = 256,
    min_height: int = 256,
    mm_model: str = "off",
    name: str = "",
    wait_seconds: int = 600,
    mode: str = "scrape_clean",
) -> dict:
    """
    制作图片数据集：抓取 + 本地去重/尺寸/去广告，打包 ZIP（默认不调用多模态，控成本）。
    多关键词时按类均分数量（如 猫,狗 count=500 → 约各 250）。
    mm_model=off|local 为本地清洗；仅显式传 qwen3.6-* 且环境 DATASET_USE_MM=1 时才用多模态。
    """
    q = (query or "").strip()
    if not q:
        raise ValueError("query 关键词不能为空，例如「猫,狗」")
    count = int(count or 50)
    wait_seconds = max(30, min(int(wait_seconds or 600), 1800))
    _ = mode

    task_id = dataset_service.start_scrape_clean(
        query=q,
        count=count,
        min_width=int(min_width or 256),
        min_height=int(min_height or 256),
        mm_model=(mm_model or "off").strip() or "off",
        name=(name or "").strip(),
    )
    deadline = time.time() + wait_seconds
    last: Optional[dict] = None
    while time.time() < deadline:
        last = dataset_service.get_progress(task_id) or {}
        status = last.get("status")
        if status == "done":
            break
        if status == "error":
            raise RuntimeError(last.get("error") or last.get("message") or "数据集任务失败")
        time.sleep(2.0)
    else:
        return {
            "ok": True,
            "mode": "scrape_clean",
            "status": "running",
            "task_id": task_id,
            "progress": last,
            "message": (
                f"任务仍在后台运行（已等待 {wait_seconds}s）。"
                f"请用 check_dataset_task(task_id={task_id!r}) 查询进度；"
                "完成后可从结果接口下载 ZIP。"
            ),
        }

    meta = dataset_service.peek_result(task_id) or {}
    if meta.get("delivery") == "link":
        token = meta.get("download_token") or ""
        return {
            "ok": True,
            "mode": "scrape_clean",
            "status": "done",
            "task_id": task_id,
            "delivery": "link",
            "filename": meta.get("download_name") or "dataset.zip",
            "size_bytes": int(meta.get("size_bytes") or 0),
            "download_api": f"/api/dataset/scrape-clean/file/{task_id}?t={token}",
            "result_api": f"/api/dataset/scrape-clean/result/{task_id}",
            "message": "文件较大，请用 download_api 下载",
        }

    popped = dataset_service.pop_inline_result(task_id)
    if not popped:
        raise RuntimeError("任务完成但结果已失效，请重试")
    if popped.get("zip_path"):
        path = Path(popped["zip_path"])
        return {
            "ok": True,
            "mode": "scrape_clean",
            "status": "done",
            "task_id": task_id,
            "filename": popped.get("download_name") or path.name,
            "download_path": str(path.resolve()),
            "size_bytes": int(popped.get("size_bytes") or path.stat().st_size),
            "message": f"已完成，输出 workspace/downloads/{path.name}",
        }
    data = popped.get("zip_bytes") or b""
    raw_name = popped.get("download_name") or "dataset.zip"
    from tools.file_utils import ensure_unique, english_slug

    # 强制英文文件名：dataset_猫_狗 → dataset_cat_dog
    stem = Path(raw_name).stem
    if re.search(r"[\u4e00-\u9fff]", stem) or not stem.lower().startswith("dataset"):
        # 从原名拆关键词再转英文
        body = stem
        if body.lower().startswith("dataset_"):
            body = body[8:]
        elif body.lower() == "dataset":
            body = ""
        slug = english_slug(body, fallback="dataset") if body else "dataset"
        stem = f"dataset_{slug}" if slug != "dataset" else "dataset"
    else:
        stem = english_slug(stem, fallback="dataset")
        if not stem.startswith("dataset"):
            stem = f"dataset_{stem}"
    out = ensure_unique(DOWNLOAD_DIR / f"{stem}.zip")
    out.write_bytes(data)
    return {
        "ok": True,
        "mode": "scrape_clean",
        "status": "done",
        "task_id": task_id,
        "filename": out.name,
        "download_path": str(out.resolve()),
        "size_bytes": out.stat().st_size,
        "message": f"已完成，输出 workspace/downloads/{out.name}",
    }


def check_dataset_task(task_id: str) -> dict:
    """查询数据集后台任务进度与下载信息。"""
    tid = (task_id or "").strip()
    if not tid:
        raise ValueError("task_id 不能为空")
    snap = dataset_service.get_progress(tid)
    if not snap:
        return {"ok": False, "error": "任务不存在或已过期", "task_id": tid}
    out = {"ok": True, **snap}
    if snap.get("status") == "done":
        meta = dataset_service.peek_result(tid) or {}
        out["delivery"] = meta.get("delivery")
        out["filename"] = meta.get("download_name")
        out["size_bytes"] = meta.get("size_bytes")
        out["result_api"] = f"/api/dataset/scrape-clean/result/{tid}"
        if meta.get("delivery") == "link":
            token = meta.get("download_token") or ""
            out["download_api"] = f"/api/dataset/scrape-clean/file/{tid}?t={token}"
    return out
