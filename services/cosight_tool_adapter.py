# -*- coding: utf-8 -*-
"""把本项目 ToolRegistry 适配为 Co-Sight Actor 可调用的 functions + OpenAI tools。"""
from __future__ import annotations

import inspect
import json
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.registry import ToolRegistry, registry as default_registry
from config import bind_request_project, bind_request_user, current_request_project_id


def _openai_params(spec_params: Dict[str, Any]) -> Dict[str, Any]:
    params = dict(spec_params or {})
    params.setdefault("type", "object")
    params.setdefault("properties", {})
    return params


def _handler_signature(properties: Dict[str, Any]) -> inspect.Signature:
    """给 **kwargs 包装器挂上具名签名，避免 Co-Sight 归一化时把合法参数剔光。"""
    params = [
        inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=None)
        for name in (properties or {}).keys()
    ]
    params.append(inspect.Parameter("kwargs", inspect.Parameter.VAR_KEYWORD))
    return inspect.Signature(params)


def build_project_tool_bundle(
    tool_registry: Optional[ToolRegistry] = None,
    *,
    user_id: Optional[int] = None,
    project_id: Optional[str] = None,
) -> Tuple[Dict[str, Callable[..., Any]], List[Dict[str, Any]]]:
    """
    返回 (functions_dict, openai_tools)。
    functions 名与 registry 工具名一致；调用前绑定用户目录与创作空间。
    Co-Sight 自带 deep_search，故排除项目侧同名工具，避免覆盖。
    """
    reg = tool_registry or default_registry
    functions: Dict[str, Callable[..., Any]] = {}
    tools: List[Dict[str, Any]] = []
    skip_names = {"deep_search"}
    fixed_project = (project_id or "").strip() or None

    for spec in reg.list_specs():
        name = spec.name
        if name in skip_names:
            continue

        openai_params = _openai_params(spec.parameters)
        properties = openai_params.get("properties") or {}

        def _make_handler(tool_name: str, props: Dict[str, Any]) -> Callable[..., Any]:
            def _handler(**kwargs: Any) -> str:
                if user_id is not None:
                    bind_request_user(int(user_id))
                # 创作空间在 Cosight 子线程里跑，闭包固定 project_id，避免 ContextVar 丢失
                pid = fixed_project or current_request_project_id()
                if pid:
                    bind_request_project(pid)
                raw = reg.call(tool_name, kwargs)
                # Co-Sight 期望工具返回可读字符串
                if isinstance(raw, str):
                    return raw
                try:
                    return json.dumps(raw, ensure_ascii=False, default=str)
                except Exception:
                    return str(raw)

            _handler.__name__ = tool_name
            _handler.__doc__ = spec.description
            _handler.__signature__ = _handler_signature(props)
            return _handler

        functions[name] = _make_handler(name, properties)
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": (spec.description or name)[:800],
                    "parameters": openai_params,
                },
            }
        )

    return functions, tools
