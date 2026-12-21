#!/usr/bin/env python
# coding=utf-8
"""
农事气象 MCP — Open-Meteo 结构化天气预报（免 API Key）

工具：
  - crop_weather_forecast  7 日预报 + 农事风险提示
  - geocode_location       地名 → 经纬度
"""
from __future__ import annotations

import json
import logging
from datetime import date
from typing import Optional

import requests
from mcp.server.fastmcp import FastMCP

logging.basicConfig(level=logging.INFO, format="[%(asctime)s][weather-mcp][%(levelname)s] %(message)s")
logger = logging.getLogger("weather-mcp")

mcp = FastMCP("crop-weather")

WMO_DESC = {
    0: "晴", 1: "大部晴朗", 2: "局部多云", 3: "多云",
    45: "雾", 48: "雾凇", 51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 71: "小雪", 73: "中雪", 75: "大雪",
    80: "阵雨", 81: "中阵雨", 82: "强阵雨", 95: "雷暴", 96: "雷暴伴冰雹", 99: "强雷暴伴冰雹",
}

# Open-Meteo 对县级地名覆盖不全，常用县域坐标兜底（避免「石门县」误解析为重庆石门）
_KNOWN_LOCATIONS = {
    "平南县": {"name": "平南县", "admin1": "广西", "country": "中国", "latitude": 23.5392, "longitude": 110.3893},
    "桂平市": {"name": "桂平市", "admin1": "广西", "country": "中国", "latitude": 23.3934, "longitude": 110.0794},
    "贵港市": {"name": "贵港市", "admin1": "广西", "country": "中国", "latitude": 23.1160, "longitude": 109.5947},
    "南宁市": {"name": "南宁市", "admin1": "广西", "country": "中国", "latitude": 22.8170, "longitude": 108.3665},
    "石门县": {"name": "石门县", "admin1": "湖南", "country": "中国", "latitude": 29.5904, "longitude": 111.3865},
    "石门": {"name": "石门县", "admin1": "湖南", "country": "中国", "latitude": 29.5904, "longitude": 111.3865},
    "常德市": {"name": "常德市", "admin1": "湖南", "country": "中国", "latitude": 29.0317, "longitude": 111.6985},
    # 智城通默认城市：Open-Meteo 对「成都市」偶发无结果，本地兜底避免 Actor 重试
    "成都": {"name": "成都", "admin1": "四川", "country": "中国", "latitude": 30.5728, "longitude": 104.0665},
    "成都市": {"name": "成都", "admin1": "四川", "country": "中国", "latitude": 30.5728, "longitude": 104.0665},
}


def _geocode(name: str) -> Optional[dict]:
    q = name.strip()
    if not q:
        return None
    if q in _KNOWN_LOCATIONS:
        return dict(_KNOWN_LOCATIONS[q])
    # 「成都市」→「成都」等去后缀再查本地表
    if q.endswith("市") and q[:-1] in _KNOWN_LOCATIONS:
        return dict(_KNOWN_LOCATIONS[q[:-1]])

    candidates = [q]
    if q.endswith("县") or q.endswith("区") or q.endswith("市"):
        candidates.append(q[:-1])
    parent_city = {
        "平南县": "贵港市", "桂平市": "贵港市",
        "石门县": "常德市",
    }
    if q in parent_city:
        candidates.append(parent_city[q])
    if "市" not in q and "县" not in q and "区" not in q and len(q) <= 8:
        candidates.append(f"{q}市")

    seen = set()
    for query in candidates:
        if query in seen:
            continue
        seen.add(query)
        if query in _KNOWN_LOCATIONS:
            return dict(_KNOWN_LOCATIONS[query])
        loc = _geocode_remote(query)
        if loc:
            return loc
    return None


def _geocode_remote(q: str) -> Optional[dict]:
    try:
        r = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": q, "count": 3, "language": "zh", "format": "json"},
            timeout=12,
        )
        r.raise_for_status()
        results = r.json().get("results") or []
        if not results:
            return None
        best = results[0]
        return {
            "name": best.get("name"),
            "admin1": best.get("admin1"),
            "country": best.get("country"),
            "latitude": best.get("latitude"),
            "longitude": best.get("longitude"),
        }
    except Exception as e:
        logger.warning("geocode failed: %s", e)
        return None


def _forecast(lat: float, lon: float, days: int = 7) -> dict:
    days = max(1, min(int(days), 14))
    r = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat,
            "longitude": lon,
            "timezone": "Asia/Shanghai",
            "forecast_days": days,
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max,"
                     "windspeed_10m_max,weathercode",
        },
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def _farming_risks(daily: dict, crop: str = None) -> list:
    risks = []
    dates = daily.get("time") or []
    precip = daily.get("precipitation_sum") or []
    prob = daily.get("precipitation_probability_max") or []
    tmax = daily.get("temperature_2m_max") or []
    wind = daily.get("windspeed_10m_max") or []
    codes = daily.get("weathercode") or []

    for i, d in enumerate(dates[:7]):
        p = precip[i] if i < len(precip) else 0
        pr = prob[i] if i < len(prob) else 0
        tx = tmax[i] if i < len(tmax) else None
        w = wind[i] if i < len(wind) else 0
        code = int(codes[i]) if i < len(codes) else 0
        if p and p >= 25:
            risks.append(f"{d}：暴雨风险（降水约{p}mm），注意果园排水、暂停喷药")
        elif pr and pr >= 70:
            risks.append(f"{d}：降雨概率高（{pr}%），慎安排采收/运输")
        if tx is not None and tx >= 35:
            risks.append(f"{d}：高温（最高{tx}℃），注意日灼、灌溉")
        if w and w >= 40:
            risks.append(f"{d}：大风（{w}km/h），加固设施、慎高空作业")
        if code in (95, 96, 99):
            risks.append(f"{d}：雷暴，停止田间作业")

    crop_l = (crop or "").strip()
    if "龙眼" in crop_l or "荔枝" in crop_l:
        month = date.today().month
        if month in (6, 7, 8):
            risks.append("龙眼/荔枝膨大期：雨热交替易裂果、病害，雨后及时排水并防病")
    return risks[:8]


@mcp.tool()
async def geocode_location(location: str) -> str:
    """将中文地名解析为经纬度（Open-Meteo 地理编码）。"""
    loc = _geocode(location)
    if not loc:
        return json.dumps({"ok": False, "error": f"未找到地点: {location}"}, ensure_ascii=False)
    return json.dumps({"ok": True, "location": location, "resolved": loc}, ensure_ascii=False, indent=2)


@mcp.tool()
async def crop_weather_forecast(location: str, days: int = 7, crop: str = None) -> str:
    """查询指定地点的结构化农事天气预报（7~14 日）及风险提示。

    Args:
        location: 城市或县区，如「贵港市」「平南县」「石门县」
        days: 预报天数，默认 7
        crop: 可选作物，如「龙眼」「橘子」，用于生成针对性风险提示
    """
    geo = _geocode(location)
    if not geo:
        return json.dumps({"ok": False, "error": f"无法解析地点: {location}"}, ensure_ascii=False)

    try:
        fc = _forecast(geo["latitude"], geo["longitude"], days)
    except Exception as e:
        return json.dumps({"ok": False, "error": f"天气预报获取失败: {e}"}, ensure_ascii=False)

    daily = fc.get("daily") or {}
    rows = []
    for i, d in enumerate(daily.get("time") or []):
        code = int(daily.get("weathercode", [0])[i]) if i < len(daily.get("weathercode", [])) else 0
        rows.append({
            "date": d,
            "weather": WMO_DESC.get(code, f"代码{code}"),
            "temp_max_c": daily.get("temperature_2m_max", [None])[i],
            "temp_min_c": daily.get("temperature_2m_min", [None])[i],
            "precip_mm": daily.get("precipitation_sum", [None])[i],
            "precip_prob_pct": daily.get("precipitation_probability_max", [None])[i],
            "wind_max_kmh": daily.get("windspeed_10m_max", [None])[i],
        })

    risks = _farming_risks(daily, crop)
    out = {
        "ok": True,
        "location": location,
        "resolved": geo,
        "source": "Open-Meteo",
        "forecast_days": len(rows),
        "daily": rows,
        "farming_risks": risks,
        "summary": (
            f"{geo.get('name')}未来{len(rows)}天："
            + (f"最高温{max(r['temp_max_c'] for r in rows if r['temp_max_c'] is not None):.0f}℃；" if rows else "")
            + (risks[0] if risks else "暂无显著农事气象风险")
        ),
    }
    return json.dumps(out, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    logger.info("crop-weather MCP Server 启动")
    mcp.run(transport="stdio")
