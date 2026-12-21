#!/usr/bin/env python
# coding=utf-8
"""
MCP 调试脚本 — 逐个检测 config/mcp_server_config.json 中的 MCP 服务。

用法（必须先进入 Co-Sight-master 目录）::

    cd D:/Dj/Co-Sight/Co-Sight-master
    python tools/debug_mcp.py
    python tools/debug_mcp.py --call
    python tools/debug_mcp.py --only baidu_maps --call
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))
except Exception:
    pass

from app.agent_dispatcher.domain.plan.action.skill.mcp.engine import MCPEngine  # noqa: E402
from app.agent_dispatcher.domain.plan.action.skill.mcp.server import _resolve_stdio_command  # noqa: E402
from app.common.domain.util.json_util import JsonUtil  # noqa: E402
from config import mcp_server_config_dir  # noqa: E402


# 各 MCP 可选 smoke-test（tool_name, arguments）
SMOKE_CALLS: dict[str, tuple[str, dict]] = {
    "baidu_maps": ("map_directions", {
        "origin": "成都东站",
        "destination": "天府广场",
        "mode": "driving",
    }),
    "amap_maps": ("maps_text_search", {
        "keywords": "天府广场",
        "city": "成都",
    }),
    "fetch": ("fetch", {
        "url": "https://example.com",
        "max_length": 2000,
    }),
    "crop_weather": ("crop_weather_forecast", {"location": "成都市", "days": 7, "crop": "出行"}),
    "city_kb": ("search_local_gov_kb", {
        "query": "居住证办理",
        "city": "成都",
        "limit": 3,
    }),
    "opinion_alert": ("scan_news_feeds", {
        "query": "成都 地铁 水质",
        "city": "成都",
        "hours": 24,
        "limit": 5,
    }),
    "agri_gov_cn": ("search_agri_subsidy_policy", {
        "query": "惠民政策",
        "province": "四川",
        "city": "成都",
    }),
    "rollinggo_hotel": ("hotel_tags", {}),
    "rollinggo_hotel_booking": ("whoami", {}),
    "rollinggo_flight": ("search_airports", {"keyword": "成都"}),
    "xhs_mcp": ("xiaohongshu_search_notes", {"keywords": "成都 舆情", "limit": 3}),
    "social_media": ("search_social", {"query": "成都 暴雨", "city": "成都", "limit_per_platform": 3}),
}


def _fix_config_paths(cfg: dict) -> dict:
    """本地 stdio MCP：用当前 Python + 绝对路径；远程 SSE / npx 保持原样。"""
    cfg = dict(cfg)
    if "url" in cfg:
        cfg.setdefault("timeout", 30)
        cfg.setdefault("sse_read_timeout", 300)
        headers = dict(cfg.get("headers") or {})
        for k, v in list(headers.items()):
            if isinstance(v, str) and v.startswith("$"):
                env_val = os.environ.get(v[1:], "").strip()
                if env_val:
                    headers[k] = env_val
        cfg["headers"] = headers
        return cfg
    if cfg.get("command") in ("npx", "node", "uvx", "cmd"):
        cfg["command"] = _resolve_stdio_command(cfg.get("command", ""))
        cfg.setdefault("cwd", ROOT)
        args = list(cfg.get("args") or [])
        fixed = []
        for arg in args:
            if isinstance(arg, str) and arg.endswith(".js") and not os.path.isabs(arg):
                fixed.append(os.path.join(ROOT, arg.replace("/", os.sep)))
            else:
                fixed.append(arg)
        cfg["args"] = fixed
        cfg_env = dict(cfg.get("env") or {})
        cfg["env"] = {**os.environ, **cfg_env}
        return cfg
    cfg["command"] = sys.executable
    cfg.setdefault("cwd", ROOT)
    args = list(cfg.get("args") or [])
    fixed = []
    for arg in args:
        if isinstance(arg, str) and arg.endswith(".py") and not os.path.isabs(arg):
            fixed.append(os.path.join(ROOT, arg.replace("/", os.sep)))
        else:
            fixed.append(arg)
    cfg["args"] = fixed
    cfg_env = dict(cfg.get("env") or {})
    cfg["env"] = {**os.environ, **cfg_env}
    return cfg


async def probe_one(name: str, raw_config: dict, do_call: bool) -> dict:
    cfg = _fix_config_paths(raw_config.get("mcp_server_config") or raw_config)
    result: dict = {"name": name, "ok": False, "tools": [], "error": None, "call": None}

    try:
        tools = await MCPEngine.get_mcp_tools(name, cfg)
        result["tools"] = [getattr(t, "name", str(t)) for t in tools]
        result["ok"] = len(tools) > 0
        if not tools:
            result["error"] = "连接成功但未返回任何工具"
    except Exception as e:
        err = str(e)
        if "Connection closed" in err and name == "baidu_maps":
            err += (
                "（常见原因：当前 Python 环境未安装 mcp-server-baidu-maps，"
                f"请执行: {sys.executable} -m pip install mcp-server-baidu-maps）"
            )
        if name == "amap_maps" and ("AMAP" in err.upper() or "key" in err.lower() or "INVALID" in err.upper()):
            err += "（请在 .env 配置 AMAP_MAPS_API_KEY，申请：https://lbs.amap.com/api/mcp-server/create-project-and-key）"
        if name == "amap_maps" and "Connection closed" in err:
            err += "（需 Node.js v22+ 与 npx；首次运行会下载 @amap/amap-maps-mcp-server）"
        if name == "xhs_mcp" and ("Connection closed" in err or "list_tools" in err or "FileNotFoundError" in err):
            err += (
                "（小红书：1) pip install uv 确保 uvx 可用；"
                "2) config 须 --with mcp==1.6.0；"
                "3) 另开终端 uvx --from xiaohongshu-automation xhs-server 并扫码登录）"
            )
        if name in ("gradio_agri", "verge-news") and ("404" in err or "Connection closed" in err or "SSE error" in err):
            err += "（远程 MCP URL 不可达或已失效，请核对 SSE 地址；也可用 Co-Sight 原生 url 方式直连）"
        result["error"] = err
        return result

    if do_call and name in SMOKE_CALLS:
        tool_name, args = SMOKE_CALLS[name]
        if tool_name not in result["tools"]:
            result["call"] = {"skipped": True, "reason": f"工具 {tool_name} 不在列表中"}
            return result
        try:
            out = await MCPEngine.invoke_mcp_tool(name, cfg, tool_name, args)
            preview = out[:500] + ("..." if len(out) > 500 else "")
            result["call"] = {"tool": tool_name, "ok": True, "preview": preview}
            if name == "baidu_maps":
                try:
                    payload = json.loads(out)
                    api_status = payload.get("status")
                    if api_status not in (0, "0", None):
                        result["call"]["ok"] = False
                        msg = payload.get("message") or payload.get("msg") or ""
                        result["call"]["hint"] = f"百度地图 API status={api_status}: {msg}"
                        if api_status in (210, "210"):
                            result["call"]["hint"] += (
                                " → 请到 https://lbsyun.baidu.com/apiconsole/key "
                                "将服务器公网 IP 加入白名单（开发可填 0.0.0.0/0）"
                            )
                except json.JSONDecodeError:
                    if "IP校验失败" in out:
                        result["call"]["ok"] = False
                        result["call"]["hint"] = "百度地图 AK IP 白名单未配置"
        except Exception as e:
            result["call"] = {"tool": tool_name, "ok": False, "error": str(e)}

    return result


def _load_skills() -> list[dict]:
    raw = JsonUtil.read_all_data(mcp_server_config_dir)
    skills = []
    for i, item in enumerate(raw):
        if "mcpServers" in item:
            print(f"[WARN] 配置项 #{i+1} 使用了 Cursor mcpServers 格式，Co-Sight 无法识别，请改为 skill_name/skill_type/mcp_server_config")
            continue
        if not item.get("skill_name") or item.get("skill_type") != "local_mcp":
            print(f"[WARN] 配置项 #{i+1} 缺少 skill_name 或 skill_type!=local_mcp，已跳过: {list(item.keys())}")
            continue
        if not item.get("mcp_server_config"):
            print(f"[WARN] 配置项 {item.get('skill_name')} 缺少 mcp_server_config，已跳过")
            continue
        skills.append(item)
    return skills


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))


async def main():
    parser = argparse.ArgumentParser(description="调试 Co-Sight MCP 服务")
    parser.add_argument("--call", action="store_true", help="调用示例工具做 smoke test")
    parser.add_argument("--only", type=str, default="", help="只测指定 skill_name")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    args = parser.parse_args()

    skills = _load_skills()
    if args.only:
        skills = [s for s in skills if s.get("skill_name") == args.only]
        if not skills:
            _safe_print(f"未找到 MCP: {args.only}")
            sys.exit(1)

    _safe_print(f"工作目录: {os.getcwd()}")
    _safe_print(f"共 {len(skills)} 个 MCP 待检测\n{'=' * 60}")

    results = []
    for skill in skills:
        name = skill.get("skill_name", "?")
        _safe_print(f"\n[{name}] 连接中...")
        r = await probe_one(name, skill, args.call)
        results.append(r)
        status = "OK" if r["ok"] else "FAIL"
        _safe_print(f"  状态: {status}")
        _safe_print(f"  工具数: {len(r['tools'])}")
        if r["tools"]:
            _safe_print(f"  工具列表: {', '.join(r['tools'])}")
        if r.get("error"):
            _safe_print(f"  错误: {r['error']}")
        if r.get("call"):
            c = r["call"]
            if c.get("skipped"):
                _safe_print(f"  调用: 跳过 — {c.get('reason')}")
            elif c.get("ok"):
                preview = c.get("preview", "") or ""
                backend_down = any(
                    k in preview
                    for k in (
                        "连接失败", "Connection refused", "无法连接",
                        "ConnectError", "All connection attempts failed", "127.0.0.1:8000",
                    )
                )
                if name == "xhs_mcp" and backend_down:
                    _safe_print(f"  调用 {c['tool']}: MCP 通，但 xhs-server 未就绪")
                    _safe_print("  请另开终端: uvx --from xiaohongshu-automation xhs-server 并扫码登录")
                else:
                    _safe_print(f"  调用 {c['tool']}: 成功")
                _safe_print(f"  预览: {preview[:200]}")
            else:
                _safe_print(f"  调用 {c.get('tool', '?')}: 失败")
                if c.get("error"):
                    _safe_print(f"  错误: {c['error']}")
                if c.get("hint"):
                    _safe_print(f"  提示: {c['hint']}")
                if c.get("preview"):
                    _safe_print(f"  返回: {c['preview'][:300]}")

    ok_count = sum(1 for r in results if r["ok"])
    _safe_print(f"\n{'=' * 60}")
    _safe_print(f"汇总: {ok_count}/{len(results)} 个 MCP 正常加载工具")

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2, default=str))

    sys.exit(0 if ok_count == len(results) else 1)


if __name__ == "__main__":
    asyncio.run(main())
