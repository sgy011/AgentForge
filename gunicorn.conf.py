# gunicorn + UvicornWorker（宝塔 gunicorn 模式 / start_bt / Docker）
# 启动：gunicorn -c gunicorn.conf.py asgi:app
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
try:
    import _boot_codecs  # noqa: F401
except Exception as e:
    print(f"gunicorn boot_codecs skip: {e}", flush=True)

_port = (os.getenv("AGENT_PORT") or os.getenv("PORT") or "5100").strip() or "5100"
bind = f"0.0.0.0:{_port}"
worker_class = "uvicorn.workers.UvicornWorker"
workers = int(os.getenv("GUNICORN_WORKERS", "2"))
threads = 1  # ASGI worker 不用 threads 模型
timeout = int(os.getenv("GUNICORN_TIMEOUT", "300"))
keepalive = 5
accesslog = "-"
errorlog = "-"
capture_output = True
preload_app = False
graceful_timeout = 30


def post_fork(server, worker):
    """每个 worker 进程再注册一次，避免 fork 后状态丢失。"""
    try:
        import _boot_codecs  # noqa: F401
        from services.codec_fix import ensure_zip_codecs

        ensure_zip_codecs()
    except Exception as e:
        server.log.warning("post_fork codec_fix: %s", e)
