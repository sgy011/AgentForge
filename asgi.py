import os
import sys

os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")

# Windows：避免 uvicorn 默认 SelectorEventLoop 导致 Playwright 无法启动浏览器
if sys.platform == "win32":
    try:
        import asyncio

        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    except Exception:
        pass

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    import _boot_codecs
except Exception as e:
    print(f"asgi _boot_codecs skip: {e}", flush=True)

# —— 日志：控制台 + 进程内轮转文件（系统 logrotate 之外的第二道保险）——
# 必须在 import app 之前完成，才能捕获 app 导入期的告警。
try:
    from config import LOG_BACKUP_COUNT, LOG_FILE, LOG_LEVEL, LOG_MAX_BYTES
    from core.observability import setup_logging

    setup_logging(
        LOG_FILE,
        level=LOG_LEVEL,
        max_bytes=LOG_MAX_BYTES,
        backup_count=LOG_BACKUP_COUNT,
    )
except Exception as e:  # 日志配置失败不能阻塞服务启动
    print(f"asgi logging skip: {e}", flush=True)

from app import app
