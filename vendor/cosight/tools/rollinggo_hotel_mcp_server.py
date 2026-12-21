#!/usr/bin/env python
# coding=utf-8
"""
RollingGo 酒店搜索 MCP — 通过 rollinggo CLI 提供酒店检索、详情与标签。

需配置环境变量 ROLLINGGO_API_KEY 或 RollingGo_API_KEY（申请：https://mcp.agentichotel.cn/apply）
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import List

from mcp.server.fastmcp import FastMCP

_ROOT = Path(__file__).resolve().parents[1]
try:
    from dotenv import load_dotenv
    load_dotenv(_ROOT / ".env")
except Exception:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s][rollinggo-hotel-mcp][%(levelname)s] %(message)s",
)
logger = logging.getLogger("rollinggo-hotel-mcp")

mcp = FastMCP("rollinggo-hotel")


def _api_key() -> str:
    key = (os.getenv("ROLLINGGO_API_KEY") or os.getenv("RollingGo_API_KEY") or "").strip()
    if not key:
        raise ValueError(
            "未配置 RollingGo API Key。请设置环境变量 ROLLINGGO_API_KEY，"
            "申请地址：https://mcp.agentichotel.cn/apply"
        )
    return key


def _resolve_npx() -> str:
    for name in ("npx", "npx.cmd"):
        path = shutil.which(name)
        if path:
            return path
    raise FileNotFoundError("未找到 npx，请先安装 Node.js：https://nodejs.org/")


async def _run_rollinggo(args: List[str], timeout: int = 120) -> str:
    return await asyncio.to_thread(_run_rollinggo_sync, args, timeout)


def _run_rollinggo_sync(args: List[str], timeout: int = 120) -> str:
    cmd = [
        _resolve_npx(),
        "--yes",
        "--package",
        "rollinggo@latest",
        "rollinggo",
        *args,
        "--format",
        "json",
    ]
    env = os.environ.copy()
    key = _api_key()
    env.setdefault("ROLLINGGO_API_KEY", key)
    env.setdefault("RollingGo_API_KEY", key)
    logger.info("exec: %s", " ".join(cmd[:8]) + " ...")
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    stdout = (proc.stdout or "").strip()
    stderr = ""
    if proc.returncode != 0:
        err = stdout or f"rollinggo 退出码 {proc.returncode}"
        return json.dumps({"ok": False, "error": err}, ensure_ascii=False)
    if not stdout:
        return json.dumps({"ok": False, "error": "rollinggo 无输出"}, ensure_ascii=False)
    try:
        json.loads(stdout)
        return stdout
    except json.JSONDecodeError:
        return json.dumps({"ok": True, "raw": stdout}, ensure_ascii=False)


@mcp.tool()
async def search_hotels(
    origin_query: str,
    place: str,
    place_type: str,
    country_code: str = "CN",
    size: int = 8,
    check_in_date: str = "",
    stay_nights: int = 1,
    adult_count: int = 2,
    distance_in_meter: int = 0,
    star_ratings: str = "",
    max_price_per_night: float = 0,
    required_tag: str = "",
) -> str:
    """按目的地搜索酒店（RollingGo）。place_type 示例：城市、机场、景点、火车站、酒店、区/县、详细地址。"""
    args = [
        "search-hotels",
        "--origin-query", origin_query,
        "--place", place,
        "--place-type", place_type,
        "--country-code", country_code,
        "--size", str(max(1, min(int(size), 20))),
    ]
    if check_in_date:
        args.extend(["--check-in-date", check_in_date, "--stay-nights", str(max(1, int(stay_nights)))])
        args.extend(["--adult-count", str(max(1, int(adult_count)))])
    if distance_in_meter > 0:
        args.extend(["--distance-in-meter", str(int(distance_in_meter))])
    if star_ratings:
        args.extend(["--star-ratings", star_ratings])
    if max_price_per_night > 0:
        args.extend(["--max-price-per-night", str(max_price_per_night)])
    if required_tag:
        for tag in required_tag.split(","):
            tag = tag.strip()
            if tag:
                args.extend(["--required-tag", tag])
    return await _run_rollinggo(args)


@mcp.tool()
async def hotel_detail(
    hotel_id: str = "",
    name: str = "",
    check_in_date: str = "",
    check_out_date: str = "",
    adult_count: int = 2,
    room_count: int = 1,
    country_code: str = "CN",
    currency: str = "CNY",
) -> str:
    """查询酒店详情与房型价格。优先使用 hotel_id，无 ID 时用 name 模糊匹配。"""
    if not hotel_id and not name:
        return json.dumps({"ok": False, "error": "hotel_id 与 name 至少提供一个"}, ensure_ascii=False)
    args = ["hotel-detail", "--country-code", country_code, "--currency", currency]
    if hotel_id:
        args.extend(["--hotel-id", hotel_id])
    else:
        args.extend(["--name", name])
    if check_in_date:
        args.extend(["--check-in-date", check_in_date])
    if check_out_date:
        args.extend(["--check-out-date", check_out_date])
    if check_in_date or check_out_date:
        args.extend([
            "--adult-count", str(max(1, int(adult_count))),
            "--room-count", str(max(1, int(room_count))),
        ])
    return await _run_rollinggo(args)


@mcp.tool()
async def hotel_tags() -> str:
    """获取酒店筛选标签元数据（用于 search_hotels 的 required_tag）。"""
    return await _run_rollinggo(["hotel-tags"], timeout=60)


if __name__ == "__main__":
    logger.info("rollinggo-hotel MCP Server 启动")
    mcp.run(transport="stdio")
