#!/usr/bin/env python
# coding=utf-8
"""
RollingGo 机票搜索 MCP — ModelScope skill: yorklu/rollinggo-flight-skill

需 ROLLINGGO_API_KEY（https://rollinggo.store/apply）
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

_TOOLS = Path(__file__).resolve().parent
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

from mcp.server.fastmcp import FastMCP

from rollinggo_npx_util import run_npx

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s][rollinggo-flight-mcp][%(levelname)s] %(message)s",
)
logger = logging.getLogger("rollinggo-flight-mcp")

mcp = FastMCP("rollinggo-flight")
_PKG = "rollinggo-flight@latest"


@mcp.tool()
async def search_airports(keyword: str) -> str:
    """按关键词搜索机场/城市代码（如「成都」「Hangzhou」）。"""
    return await run_npx(_PKG, ["search-airports", "--keyword", keyword], timeout=90)


@mcp.tool()
async def search_flights(
    from_date: str,
    trip_type: str,
    adult_number: int = 1,
    child_number: int = 0,
    cabin_grade: str = "ECONOMY",
    from_city: str = "",
    to_city: str = "",
    from_airport: str = "",
    to_airport: str = "",
    ret_date: str = "",
) -> str:
    """搜索机票。trip_type 为 ONE_WAY 或 ROUND_TRIP；舱位 ECONOMY/PREMIUM_ECONOMY/BUSINESS/FIRST。"""
    if not from_city and not from_airport:
        return json.dumps({"ok": False, "error": "from_city 与 from_airport 至少提供一个"}, ensure_ascii=False)
    if not to_city and not to_airport:
        return json.dumps({"ok": False, "error": "to_city 与 to_airport 至少提供一个"}, ensure_ascii=False)
    args = [
        "search-flights",
        "--from-date", from_date,
        "--trip-type", trip_type,
        "--adult-number", str(max(1, int(adult_number))),
        "--child-number", str(max(0, int(child_number))),
        "--cabin-grade", cabin_grade,
    ]
    if from_city:
        args.extend(["--from-city", from_city])
    else:
        args.extend(["--from-airport", from_airport])
    if to_city:
        args.extend(["--to-city", to_city])
    else:
        args.extend(["--to-airport", to_airport])
    if ret_date:
        args.extend(["--ret-date", ret_date])
    return await run_npx(_PKG, args, timeout=120)


if __name__ == "__main__":
    logger.info("rollinggo-flight MCP Server 启动")
    mcp.run(transport="stdio")
