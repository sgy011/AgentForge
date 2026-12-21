# -*- coding: utf-8 -*-
"""文生图：OpenAI 兼容 /images/generations（默认 qwen-image-3.0 @ maas.qianwenaiapi.com）。"""
from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any, Optional
from urllib.request import Request, urlopen

from openai import OpenAI

from config import (
    DOWNLOAD_DIR,
    IMAGE_GEN_API_KEY,
    IMAGE_GEN_BASE_URL,
    IMAGE_GEN_MODEL,
    IMAGE_GEN_SIZE,
    LLM_TIMEOUT,
)
from tools.file_utils import ensure_unique, public_result, safe_stem


def _download_url(url: str, timeout: float = 120.0) -> bytes:
    req = Request(url, headers={"User-Agent": "AgentForge/1.0"})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def generate_image(
    prompt: str = "",
    output_name: str = "",
    size: str = "",
    model: str = "",
    n: int = 1,
    requirement: str = "",
) -> dict:
    """
    根据文字描述生成图片，保存到 workspace/downloads。
    prompt / requirement 其一即可。
    """
    text = (prompt or requirement or "").strip()
    if not text:
        raise ValueError("请提供 prompt（要生成的画面描述）")
    key = (IMAGE_GEN_API_KEY or "").strip()
    if not key:
        raise RuntimeError(
            "未配置 IMAGE_GEN_API_KEY / QWEN_API_KEY，无法调用文生图模型"
        )
    base = (IMAGE_GEN_BASE_URL or "").rstrip("/")
    use_model = (model or IMAGE_GEN_MODEL or "qwen-image-3.0").strip()
    use_size = (size or IMAGE_GEN_SIZE or "1328x1328").strip()
    # OpenAI 协议用 宽x高
    use_size = use_size.replace("*", "x").replace("×", "x")
    count = max(1, min(int(n or 1), 4))

    client = OpenAI(api_key=key, base_url=base, timeout=max(LLM_TIMEOUT, 180))
    try:
        resp = client.images.generate(
            model=use_model,
            prompt=text,
            n=count,
            size=use_size,  # type: ignore[arg-type]
        )
    except TypeError:
        # 部分网关不认 size 枚举，改用 extra_body
        resp = client.images.generate(
            model=use_model,
            prompt=text,
            n=count,
            extra_body={"size": use_size, "prompt_extend": True},
        )
    except Exception as e:
        # 再试带 prompt_extend
        try:
            resp = client.images.generate(
                model=use_model,
                prompt=text,
                n=count,
                size=use_size,  # type: ignore[arg-type]
                extra_body={"prompt_extend": True},
            )
        except Exception:
            raise RuntimeError(f"文生图失败（{use_model}）：{e}") from e

    items = list(getattr(resp, "data", None) or [])
    if not items:
        raise RuntimeError("文生图未返回图片数据")

    stem = safe_stem(output_name or text[:24] or "generated", "generated")
    paths: list[str] = []
    filenames: list[str] = []
    primary: Optional[dict] = None

    for idx, item in enumerate(items):
        raw: Optional[bytes] = None
        b64 = getattr(item, "b64_json", None) or (
            item.get("b64_json") if isinstance(item, dict) else None
        )
        url = getattr(item, "url", None) or (
            item.get("url") if isinstance(item, dict) else None
        )
        if b64:
            raw = base64.b64decode(b64)
        elif url:
            raw = _download_url(str(url))
        if not raw:
            continue
        suffix = ".png"
        if raw[:3] == b"\xff\xd8\xff":
            suffix = ".jpg"
        elif raw[:4] == b"RIFF":
            suffix = ".webp"
        name = f"{stem}{'' if count == 1 and idx == 0 else f'_{idx + 1}'}{suffix}"
        out = ensure_unique(DOWNLOAD_DIR / name)
        out.write_bytes(raw)
        info = public_result(out)
        paths.append(str(out))
        filenames.append(out.name)
        if primary is None:
            primary = info

    if not primary:
        raise RuntimeError("文生图返回无法解析（无 url / b64_json）")

    result: dict[str, Any] = dict(primary)
    result.update(
        {
            "ok": True,
            "prompt": text,
            "model": use_model,
            "size": use_size,
            "count": len(filenames),
            "filenames": filenames,
            "paths": paths,
            "message": f"已生成图片（{use_model}）×{len(filenames)}",
        }
    )
    return result


def generate_image_bytes(prompt: str, *, size: str = "", model: str = "") -> bytes:
    """供内部调用：返回首张图片字节。"""
    r = generate_image(prompt=prompt, size=size, model=model, n=1)
    path = (r.get("paths") or [None])[0]
    if not path:
        raise RuntimeError("文生图无本地路径")
    return Path(path).read_bytes()
