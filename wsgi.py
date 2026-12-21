# -*- coding: utf-8 -*-
"""ASGI 入口：uvicorn asgi:app  或  gunicorn -c gunicorn.conf.py asgi:app"""
try:
    import _boot_codecs  # noqa: F401, E402
except Exception as e:
    print(f"asgi _boot_codecs skip: {e}", flush=True)

from app import app  # noqa: F401
