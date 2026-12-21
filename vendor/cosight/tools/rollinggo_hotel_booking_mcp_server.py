#!/usr/bin/env python
# coding=utf-8
"""
RollingGo 酒店预订 MCP — ModelScope skill: yorklu/rollinggo-hotel-booking

通过 @rollinggo/hotel 的 rgh CLI 提供搜索、详情、价格锁定与下单。
OAuth 登录：先 whoami，未登录则 login 并将授权链接返回给用户。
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
    format="[%(asctime)s][rollinggo-hotel-booking-mcp][%(levelname)s] %(message)s",
)
logger = logging.getLogger("rollinggo-hotel-booking-mcp")

mcp = FastMCP("rollinggo-hotel-booking")
_PKG = "@rollinggo/hotel@latest"


async def _rgh(args: list, timeout: int = 120, capture_stderr: bool = False) -> str:
    return await run_npx(_PKG, ["rgh", *args], timeout=timeout, use_pkg_flag=True, capture_stderr=capture_stderr)


@mcp.tool()
async def whoami() -> str:
    """检查 RollingGo 酒店 OAuth 登录状态。"""
    return await _rgh(["whoami"], timeout=30, capture_stderr=True)


@mcp.tool()
async def login() -> str:
    """发起 OAuth 登录，返回授权链接（请转发给用户点击）。"""
    return await _rgh(["login"], timeout=120, capture_stderr=True)


@mcp.tool()
async def hotel_tags() -> str:
    """获取酒店筛选标签字典。"""
    return await _rgh(["hotel-tags"], timeout=60)


@mcp.tool()
async def search_hotels(
    origin_query: str,
    place: str,
    place_type: str,
    check_in_date: str = "",
    stay_nights: int = 1,
    adult_count: int = 2,
    star_ratings: str = "",
    max_price_per_night: float = 0,
    preferred_tag: str = "",
    required_tag: str = "",
    size: int = 5,
) -> str:
    """搜索酒店。place_type：城市、机场、景点、火车站、地铁站、酒店、区/县、详细地址。"""
    args = [
        "search-hotels",
        "--origin-query", origin_query,
        "--place", place,
        "--place-type", place_type,
        "--size", str(max(1, min(int(size), 10))),
    ]
    if check_in_date:
        args.extend(["--check-in-date", check_in_date, "--stay-nights", str(max(1, int(stay_nights)))])
        args.extend(["--adult-count", str(max(1, int(adult_count)))])
    if star_ratings:
        args.extend(["--star-ratings", star_ratings])
    if max_price_per_night > 0:
        args.extend(["--max-price-per-night", str(max_price_per_night)])
    for tag in (preferred_tag or "").split(","):
        tag = tag.strip()
        if tag:
            args.extend(["--preferred-tag", tag])
    for tag in (required_tag or "").split(","):
        tag = tag.strip()
        if tag:
            args.extend(["--required-tag", tag])
    return await _rgh(args)


@mcp.tool()
async def hotel_detail(
    hotel_id: str,
    check_in_date: str,
    check_out_date: str,
    adult_count: int = 2,
    room_count: int = 1,
) -> str:
    """查询酒店房型与实时价格。"""
    return await _rgh([
        "hotel-detail",
        "--hotel-id", hotel_id,
        "--check-in-date", check_in_date,
        "--check-out-date", check_out_date,
        "--adult-count", str(max(1, int(adult_count))),
        "--room-count", str(max(1, int(room_count))),
    ])


@mcp.tool()
async def price_confirm(
    hotel_id: str,
    rate_plan_id: str,
    check_in_date: str,
    check_out_date: str,
    rooms: int = 1,
    adults: int = 2,
) -> str:
    """锁定房型价格，获取 referenceNo（约 15–30 分钟有效）。"""
    return await _rgh([
        "price-confirm",
        "--hotel-id", hotel_id,
        "--rate-plan-id", rate_plan_id,
        "--check-in-date", check_in_date,
        "--check-out-date", check_out_date,
        "--rooms", str(max(1, int(rooms))),
        "--adults", str(max(1, int(adults))),
    ])


@mcp.tool()
async def book(
    reference_no: str,
    first_name: str,
    last_name: str,
    email: str,
) -> str:
    """创建酒店订单（需先 price_confirm）。联系人姓名为拼音/英文。"""
    return await _rgh([
        "book",
        "--reference-no", reference_no,
        "--first-name", first_name,
        "--last-name", last_name,
        "--email", email,
    ])


@mcp.tool()
async def orders() -> str:
    """查询历史酒店订单列表。"""
    return await _rgh(["orders"], timeout=60)


if __name__ == "__main__":
    logger.info("rollinggo-hotel-booking MCP Server 启动")
    mcp.run(transport="stdio")
