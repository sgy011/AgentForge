#!/usr/bin/env python
# coding=utf-8
"""
政务政策检索 MCP — 惠民/民生政策搜索（gov.cn 优先）

工具：
  - search_agri_subsidy_policy  政策搜索（保留工具名以兼容既有编排）
"""
from __future__ import annotations

import json
import logging
import os
import sys

from mcp.server.fastmcp import FastMCP

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from farmer_data_bridge import search_agri_subsidy_policy as _bridge_search_policy

logging.basicConfig(level=logging.INFO, format="[%(asctime)s][agri-gov-cn][%(levelname)s] %(message)s")
logger = logging.getLogger("agri-gov-cn")

mcp = FastMCP("agri-gov-cn")


@mcp.tool()
async def search_agri_subsidy_policy(
    query: str,
    province: str = None,
    city: str = None,
) -> str:
    """检索国家/地方惠民与政务政策（搜索 + 抓取 gov.cn 正文）。

    Args:
        query: 政策主题，如「居住证办理」「医保报销」「惠民补贴」
        province: 省份，如「四川」「四川省」
        city: 地市，如「成都」「成都市」
    """
    logger.info("search_agri_subsidy_policy q=%s province=%s city=%s", query, province, city)
    try:
        result = _bridge_search_policy(query, province=province, city=city)
        return json.dumps(result, ensure_ascii=False, indent=2, default=str)
    except Exception as e:
        logger.exception("policy search failed")
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)


if __name__ == "__main__":
    logger.info("agri-gov-cn MCP Server 启动")
    mcp.run(transport="stdio")
