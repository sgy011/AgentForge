# -*- coding: utf-8 -*-
"""每个登录用户的智能体配置：自定义模型、MCP、Skill。"""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import WORKSPACE

_MASK = "••••••••"


def _path(user_id: int) -> Path:
    p = WORKSPACE / "users" / str(int(user_id)) / "studio.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _blank() -> Dict[str, Any]:
    return {
        "model": {
            "use_custom": False,
            "base_url": "",
            "api_key": "",
            "model_name": "",
        },
        "mcp": [],
        "skills": [],
    }


def load_studio(user_id: Optional[int]) -> Dict[str, Any]:
    data = _blank()
    if user_id is None:
        return data
    p = _path(int(user_id))
    if not p.is_file():
        return data
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return data
    if isinstance(raw, dict):
        model = raw.get("model") if isinstance(raw.get("model"), dict) else {}
        data["model"].update({k: model.get(k, data["model"].get(k)) for k in data["model"]})
        data["model"]["use_custom"] = bool(data["model"].get("use_custom"))
        data["mcp"] = [x for x in (raw.get("mcp") or []) if isinstance(x, dict)]
        data["skills"] = [x for x in (raw.get("skills") or []) if isinstance(x, dict)]
    return data


def _clean_id(v: Any) -> str:
    s = str(v or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_\-]{4,40}", s):
        return s
    return uuid.uuid4().hex[:12]


def parse_skill_markdown(text: str, filename: str = "") -> Optional[Dict[str, Any]]:
    """从 SKILL.md / .md 解析 name、description、content。"""
    raw = (text or "").strip()
    if not raw:
        return None
    name = ""
    description = ""
    body = raw
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end > 0:
            fm = raw[3:end].strip()
            body = raw[end + 4 :].lstrip("\n")
            for line in fm.splitlines():
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                key = k.strip().lower()
                val = v.strip().strip("\"'")
                if key == "name":
                    name = val[:80]
                elif key == "description":
                    description = val[:200]
    if not name:
        stem = Path(filename or "skill").stem
        if stem.lower() in ("skill", "skills"):
            # 取父目录名更合理，否则用首个标题
            m = re.search(r"^#\s+(.+)$", body, re.M)
            name = (m.group(1).strip() if m else "uploaded-skill")[:80]
        else:
            name = stem[:80]
    content = body.strip()[:8000]
    if not content:
        return None
    if not description:
        m = re.search(r"^#\s+(.+)$", content, re.M)
        if m:
            description = m.group(1).strip()[:200]
    return {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "description": description,
        "content": content,
        "enabled": True,
        "source_file": str(filename or "")[:120],
    }


def add_skills_from_uploads(user_id: int, files: List[Dict[str, str]]) -> Dict[str, Any]:
    """files: [{filename, text}, ...]；合并进现有 skills（同名则替换）。"""
    data = load_studio(user_id)
    skills = list(data.get("skills") or [])
    by_name = {str(s.get("name") or "").lower(): i for i, s in enumerate(skills)}
    added = []
    for f in files or []:
        parsed = parse_skill_markdown(str(f.get("text") or ""), str(f.get("filename") or ""))
        if not parsed:
            continue
        key = parsed["name"].lower()
        if key in by_name:
            old = skills[by_name[key]]
            parsed["id"] = old.get("id") or parsed["id"]
            skills[by_name[key]] = parsed
        else:
            by_name[key] = len(skills)
            skills.append(parsed)
        added.append(parsed["name"])
    data["skills"] = skills[:30]
    _path(user_id).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"studio": data, "added": added}


def save_studio(user_id: int, incoming: Dict[str, Any]) -> Dict[str, Any]:
    prev = load_studio(user_id)
    model_in = incoming.get("model") if isinstance(incoming.get("model"), dict) else {}
    model = dict(prev["model"])
    model["use_custom"] = bool(model_in.get("use_custom"))
    model["base_url"] = str(model_in.get("base_url") or "").strip().rstrip("/")
    model["model_name"] = str(model_in.get("model_name") or "").strip()
    key_in = str(model_in.get("api_key") or "").strip()
    if key_in and key_in != _MASK and "•" not in key_in:
        model["api_key"] = key_in
    elif not model["use_custom"] and key_in == "":
        # 关闭自定义时保留旧 key，方便重新打开
        pass

    mcp: List[Dict[str, Any]] = []
    for item in incoming.get("mcp") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:80]
        if not name:
            continue
        transport = str(item.get("transport") or "http").strip().lower()
        # 安全策略：仅允许 HTTP/HTTPS，拒绝 stdio
        if transport == "stdio":
            raise ValueError("stdio MCP 已禁用，请使用 HTTP/HTTPS 地址")
        if transport != "http":
            transport = "http"
        url = str(item.get("url") or "").strip()[:500]
        if url:
            from services.user_mcp import validate_mcp_http_url

            try:
                url = validate_mcp_http_url(url)
            except ValueError as e:
                raise ValueError(f"MCP「{name}」: {e}") from e
        elif item.get("enabled", True):
            raise ValueError(f"MCP「{name}」缺少 HTTP 地址")
        mcp.append(
            {
                "id": _clean_id(item.get("id")),
                "name": name,
                "transport": "http",
                "url": url,
                "command": "",
                "enabled": bool(item.get("enabled", True)),
            }
        )

    skills: List[Dict[str, Any]] = []
    for item in incoming.get("skills") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:80]
        content = str(item.get("content") or "").strip()
        if not name or not content:
            continue
        skills.append(
            {
                "id": _clean_id(item.get("id")),
                "name": name,
                "description": str(item.get("description") or "").strip()[:200],
                "content": content[:8000],
                "enabled": bool(item.get("enabled", True)),
                "source_file": str(item.get("source_file") or "").strip()[:120],
            }
        )

    data = {"model": model, "mcp": mcp[:20], "skills": skills[:30]}
    _path(user_id).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def public_studio(data: Dict[str, Any]) -> Dict[str, Any]:
    out = json.loads(json.dumps(data, ensure_ascii=False))
    key = str((out.get("model") or {}).get("api_key") or "")
    if key:
        out["model"]["api_key"] = _MASK
        out["model"]["has_key"] = True
    else:
        out["model"]["has_key"] = False
    return out


def llm_overrides(data: Dict[str, Any]) -> Optional[Dict[str, str]]:
    model = data.get("model") or {}
    if not model.get("use_custom"):
        return None
    key = str(model.get("api_key") or "").strip()
    base = str(model.get("base_url") or "").strip()
    name = str(model.get("model_name") or "").strip()
    if not (key and base and name):
        return None
    return {"api_key": key, "base_url": base, "model": name}


def extra_system_text(data: Dict[str, Any]) -> str:
    parts: List[str] = []
    skills = [s for s in (data.get("skills") or []) if s.get("enabled") and s.get("content")]
    if skills:
        blocks = []
        for s in skills:
            title = s.get("name") or "技能"
            desc = (s.get("description") or "").strip()
            body = (s.get("content") or "").strip()
            head = f"### {title}"
            if desc:
                head += f"\n{desc}"
            blocks.append(head + "\n" + body)
        parts.append(
            "【用户自定义 Skill】以下技能已启用，处理相关请求时必须遵守，优先于泛化回答：\n\n"
            + "\n\n".join(blocks)
        )
    mcp = [m for m in (data.get("mcp") or []) if m.get("enabled")]
    if mcp:
        lines = []
        for m in mcp:
            if (m.get("transport") or "http") != "http":
                continue
            how = m.get("url") or ""
            lines.append(f"- id={m.get('id')} name={m.get('name')} transport=http target={how}")
        if lines:
            parts.append(
                "【用户 MCP】需要外部工具时调用 user_mcp_call(server_id, tool_name, arguments)。"
                "仅 HTTP/HTTPS；stdio 不可用。"
                "先根据名称选择服务器；不知道工具名时可先把 tool_name 设为 __list__ 列出工具。\n"
                + "\n".join(lines)
            )
    return "\n\n".join(parts).strip()
