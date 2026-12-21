"""图片数据集制作：后台抓取清洗任务、进度推送与 ZIP 下载。"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

try:
    from services.codec_fix import ensure_zip_codecs

    ensure_zip_codecs()
except Exception:
    pass

from werkzeug.utils import secure_filename

from vendor.dataset_query import queries_display_label, scrape_image_url_items
from vendor.image_dataset_cleaner import CleanConfig, clean_images, write_report_jsonl

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_tasks: Dict[str, Dict[str, Any]] = {}
_user_active: Dict[int, str] = {}


def _inline_max_bytes() -> int:
    mb = int(os.getenv("DATASET_ZIP_INLINE_MAX_MB", "500"))
    return max(1, mb) * 1024 * 1024


def _export_ttl_seconds() -> int:
    hours = int(os.getenv("DATASET_EXPORT_TTL_HOURS", "24"))
    return max(1, hours) * 3600


def _exports_root(download_folder: Path) -> Path:
    root = download_folder / "dataset_exports"
    root.mkdir(parents=True, exist_ok=True)
    return root


def purge_expired_exports(download_folder: Path) -> None:
    """删除超过 TTL 的导出目录。"""
    root = _exports_root(download_folder)
    if not root.is_dir():
        return
    cutoff = time.time() - _export_ttl_seconds()
    for child in root.iterdir():
        if not child.is_dir():
            continue
        try:
            if child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
                logger.info("purged expired dataset export %s", child.name)
        except OSError:
            pass


def make_download_token(
    task_id: str, user_id: int, secret_key: str
) -> Tuple[str, int]:
    expires_at = int(time.time()) + _export_ttl_seconds()
    payload = f"{task_id}:{user_id}:{expires_at}"
    sig = hmac.new(
        secret_key.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{expires_at}.{sig}", expires_at


def verify_download_token(
    task_id: str, user_id: int, token: str, secret_key: str
) -> bool:
    if not token or "." not in token:
        return False
    expires_s, sig = token.split(".", 1)
    try:
        expires_at = int(expires_s)
    except ValueError:
        return False
    if expires_at < int(time.time()):
        return False
    payload = f"{task_id}:{user_id}:{expires_at}"
    expected = hmac.new(
        secret_key.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, sig)


def _task_snapshot(task_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        t = _tasks.get(task_id)
        if not t:
            return None
        snap: Dict[str, Any] = {
            "status": t.get("status"),
            "stage": t.get("stage"),
            "current": t.get("current", 0),
            "total": t.get("total", 0),
            "message": t.get("message", ""),
            "error": t.get("error"),
        }
        if t.get("status") == "done":
            snap["delivery"] = t.get("delivery", "inline")
            snap["download_url"] = t.get("download_url", "")
            if t.get("size_bytes") is not None:
                snap["size_bytes"] = t["size_bytes"]
        return snap


def get_task_progress(task_id: str) -> Optional[Dict[str, Any]]:
    return _task_snapshot(task_id)


def user_has_active_task(user_id: int) -> bool:
    with _lock:
        tid = _user_active.get(user_id)
        if not tid:
            return False
        t = _tasks.get(tid)
        return bool(t and t.get("status") == "running")


def get_user_active_task_info(user_id: int) -> Optional[Dict[str, Any]]:
    """返回当前用户进行中的任务（供页面刷新后恢复）。"""
    with _lock:
        tid = _user_active.get(user_id)
        if not tid:
            return None
        t = _tasks.get(tid)
        if not t or t.get("status") != "running":
            return None
        snap = _task_snapshot(tid)
        if not snap:
            return None
        return {"task_id": tid, **snap}


def get_task_progress_for_user(task_id: str, user_id: int) -> Optional[Dict[str, Any]]:
    """按用户校验后返回任务进度快照（非 SSE 轮询用）。"""
    with _lock:
        t = _tasks.get(task_id)
        if not t or t.get("user_id") != user_id:
            return None
    snap = _task_snapshot(task_id)
    if not snap:
        return None
    return {"task_id": task_id, **snap}


def _stage_message(stage: str, current: int, total: int) -> str:
    messages = {
        "scraping": "正在抓取图片链接…",
        "downloading": f"正在下载图片 ({current}/{total})…",
        "filtering": f"本地过滤中 ({current}/{total})…",
        "ai_cleaning": f"AI 清洗中 ({current}/{total})…",
        "saving": "保存结果中…",
        "done": f"处理完成，共保留 {current} 张图片",
    }
    return messages.get(stage, f"处理中… {stage} {current}/{total}")


def _set_progress(task_id: str, stage: str, current: int, total: int, message: str = "") -> None:
    with _lock:
        t = _tasks.get(task_id)
        if not t or t.get("status") != "running":
            return
        t["stage"] = stage
        t["current"] = current
        t["total"] = total
        t["message"] = message or _stage_message(stage, current, total)


def _finish_task_inline(task_id: str, *, zip_bytes: bytes, download_name: str) -> None:
    with _lock:
        t = _tasks.get(task_id)
        if not t:
            return
        t["delivery"] = "inline"
        t["zip_bytes"] = zip_bytes
        t["download_name"] = download_name
        t["size_bytes"] = len(zip_bytes)
        t["download_url"] = f"/api/dataset/scrape-clean/result/{task_id}"
        t["status"] = "done"
        t["stage"] = "done"
        t["message"] = "处理完成，可下载"
        uid = t.get("user_id")
        if uid is not None and _user_active.get(uid) == task_id:
            _user_active.pop(uid, None)


def _finish_task_link(
    task_id: str,
    *,
    zip_path: Path,
    download_name: str,
    download_token: str,
    expires_at: int,
    size_bytes: int,
) -> None:
    with _lock:
        t = _tasks.get(task_id)
        if not t:
            return
        t["delivery"] = "link"
        t["zip_path"] = str(zip_path)
        t["download_name"] = download_name
        t["download_token"] = download_token
        t["expires_at"] = expires_at
        t["size_bytes"] = size_bytes
        t["download_url"] = f"/api/dataset/scrape-clean/file/{task_id}?t={download_token}"
        t["status"] = "done"
        t["stage"] = "done"
        t["message"] = (
            f"处理完成（{size_bytes / (1024 * 1024):.1f} MB），请使用下载链接（迅雷等）"
        )
        uid = t.get("user_id")
        if uid is not None and _user_active.get(uid) == task_id:
            _user_active.pop(uid, None)


def _fail_task(task_id: str, error: str) -> None:
    with _lock:
        t = _tasks.get(task_id)
        if not t:
            return
        t["status"] = "error"
        t["error"] = error
        t["message"] = error
        uid = t.get("user_id")
        if uid is not None and _user_active.get(uid) == task_id:
            _user_active.pop(uid, None)


def peek_task_result(task_id: str, user_id: int) -> Optional[Dict[str, Any]]:
    """查看已完成任务结果元数据（link 模式不删除文件）。"""
    with _lock:
        t = _tasks.get(task_id)
        if not t or t.get("user_id") != user_id:
            return None
        if t.get("status") != "done":
            return None
        delivery = t.get("delivery") or "inline"
        base = {
            "delivery": delivery,
            "download_name": t.get("download_name") or "dataset.zip",
            "size_bytes": int(t.get("size_bytes") or 0),
        }
        if delivery == "link":
            base["download_token"] = t.get("download_token") or ""
            base["expires_at"] = int(t.get("expires_at") or 0)
            base["zip_path"] = t.get("zip_path") or ""
            return base
        base["zip_bytes"] = t.get("zip_bytes") or b""
        return base


def pop_inline_task_result(task_id: str, user_id: int) -> Optional[Dict[str, Any]]:
    """取出 inline 任务 zip 并移除内存记录。"""
    with _lock:
        t = _tasks.get(task_id)
        if not t or t.get("user_id") != user_id:
            return None
        if t.get("status") != "done" or t.get("delivery") != "inline":
            return None
        payload = {
            "delivery": "inline",
            "zip_bytes": t.get("zip_bytes") or b"",
            "download_name": t.get("download_name") or "dataset.zip",
            "size_bytes": int(t.get("size_bytes") or 0),
        }
        _tasks.pop(task_id, None)
        return payload


def get_task_owner_id(task_id: str) -> Optional[int]:
    with _lock:
        t = _tasks.get(task_id)
        if not t:
            return None
        uid = t.get("user_id")
        return int(uid) if uid is not None else None


def open_task_zip_path(
    task_id: str, user_id: int, token: str, secret_key: str
) -> Optional[Path]:
    """校验签名后返回磁盘 zip 路径（link 模式）。"""
    if not verify_download_token(task_id, user_id, token, secret_key):
        return None
    with _lock:
        t = _tasks.get(task_id)
        if not t or t.get("user_id") != user_id:
            return None
        if t.get("status") != "done" or t.get("delivery") != "link":
            return None
        path = Path(t.get("zip_path") or "")
    if not path.is_file():
        return None
    return path


def pop_task_result(task_id: str, user_id: int) -> Optional[Dict[str, Any]]:
    """兼容旧调用：仅 inline 模式弹出。"""
    return pop_inline_task_result(task_id, user_id)


def start_scrape_clean_job(
    *,
    user_id: int,
    upload_folder: Path,
    download_folder: Path,
    secret_key: str,
    queries: list,
    count: int,
    min_w: int,
    min_h: int,
    mm_model: str,
    name: str,
) -> str:
    """注册任务并在后台线程执行；若该用户已有 running 任务则抛出 RuntimeError。"""
    purge_expired_exports(download_folder)

    with _lock:
        if user_id in _user_active:
            active_id = _user_active[user_id]
            active = _tasks.get(active_id)
            if active and active.get("status") == "running":
                raise RuntimeError("已有数据集任务正在处理，请等待完成后再试")

        task_id = uuid.uuid4().hex[:12]
        _tasks[task_id] = {
            "user_id": user_id,
            "status": "running",
            "stage": "scraping",
            "current": 0,
            "total": count,
            "message": "正在抓取图片链接…",
            "upload_folder": str(upload_folder),
            "download_folder": str(download_folder),
            "secret_key": secret_key,
        }
        _user_active[user_id] = task_id

    def _worker() -> None:
        execute_scrape_clean(
            task_id,
            upload_folder=upload_folder,
            download_folder=download_folder,
            secret_key=secret_key,
            queries=queries,
            count=count,
            min_w=min_w,
            min_h=min_h,
            mm_model=mm_model,
            name=name,
        )

    thread = threading.Thread(target=_worker, name=f"dataset-clean-{task_id}", daemon=True)
    thread.start()
    return task_id


def execute_scrape_clean(
    task_id: str,
    *,
    upload_folder: Path,
    download_folder: Path,
    secret_key: str,
    queries: list,
    count: int,
    min_w: int,
    min_h: int,
    mm_model: str,
    name: str,
) -> None:
    label = queries_display_label(queries)
    try:
        max_links = int(os.getenv("DATASET_SCRAPE_MAX_LINKS", "1200"))
        delay_ms = int(os.getenv("DATASET_SCRAPE_DELAY_MS", "150"))
        timeout_sec = int(os.getenv("DATASET_SCRAPE_TIMEOUT_SEC", "30"))

        _set_progress(task_id, "scraping", 0, count, "正在抓取图片链接…")
        url_items = scrape_image_url_items(
            queries,
            count,
            max_links=max_links,
            delay_ms=delay_ms,
            timeout_sec=timeout_sec,
            headless=True,
        )
        if not url_items:
            _fail_task(task_id, "未抓取到图片链接，请稍后重试或换关键词")
            return

        _set_progress(task_id, "downloading", 0, len(url_items), f"已获取 {len(url_items)} 条链接，开始下载…")

        tmp_id = uuid.uuid4().hex
        tmp_dir = upload_folder / f"_scrape_{tmp_id}"
        out_dir = tmp_dir / "images"
        tmp_dir.mkdir(parents=True, exist_ok=True)

        def on_progress(stage: str, current: int, total: int) -> None:
            _set_progress(task_id, stage, current, total)

        dl_name = (secure_filename(name) or "dataset").strip() + ".zip"
        export_dir = _exports_root(download_folder) / task_id
        export_dir.mkdir(parents=True, exist_ok=True)
        zip_path = export_dir / dl_name

        try:
            cfg = CleanConfig(
                query=label,
                count=count,
                mm_model=mm_model or "",
                min_width=min_w,
                min_height=min_h,
                enable_ad_filter=True,
                enable_nsfw=False,
                enable_match_query=False,
                use_mm=False,
            )
            report, kept = clean_images(
                url_items, out_dir, cfg=cfg, progress_callback=on_progress
            )
            report_path = tmp_dir / "report.jsonl"
            write_report_jsonl(report, report_path)

            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(out_dir.glob("*")):
                    if p.is_file():
                        zf.write(p, arcname=f"images/{p.name}")
                zf.write(report_path, arcname="report.jsonl")
        finally:
            try:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass

        if not zip_path.is_file():
            _fail_task(task_id, "打包失败，未生成 zip 文件")
            return

        size_bytes = zip_path.stat().st_size

        with _lock:
            t = _tasks.get(task_id)
            uid = int(t["user_id"]) if t and t.get("user_id") is not None else 0

        if size_bytes > _inline_max_bytes():
            token, expires_at = make_download_token(task_id, uid, secret_key)
            _finish_task_link(
                task_id,
                zip_path=zip_path,
                download_name=dl_name,
                download_token=token,
                expires_at=expires_at,
                size_bytes=size_bytes,
            )
            logger.info(
                "dataset scrape-clean task %s done (link): kept=%d size=%d bytes",
                task_id,
                len(kept),
                size_bytes,
            )
        else:
            zip_bytes = zip_path.read_bytes()
            try:
                zip_path.unlink()
                if export_dir.exists() and not any(export_dir.iterdir()):
                    export_dir.rmdir()
            except OSError:
                pass
            _finish_task_inline(
                task_id,
                zip_bytes=zip_bytes,
                download_name=dl_name,
            )
            logger.info(
                "dataset scrape-clean task %s done (inline): kept=%d size=%d bytes",
                task_id,
                len(kept),
                size_bytes,
            )
    except Exception as e:
        logger.exception("dataset scrape-clean task %s failed", task_id)
        _fail_task(task_id, str(e))
