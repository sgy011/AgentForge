"""工具基类与注册表"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: Dict[str, Any]
    handler: Callable[..., Any]
    category: str = "general"

    def openai_schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: Dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(name)

    def list_specs(self) -> List[ToolSpec]:
        return list(self._tools.values())

    def openai_tools(self, *, exclude: Optional[set] = None) -> List[Dict[str, Any]]:
        skip = exclude or set()
        return [t.openai_schema() for t in self._tools.values() if t.name not in skip]

    def call(self, name: str, arguments: Any) -> str:
        spec = self._tools.get(name)
        if not spec:
            return json.dumps({"ok": False, "error": f"未知工具: {name}"}, ensure_ascii=False)
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments) if arguments.strip() else {}
            except json.JSONDecodeError:
                arguments = {"raw": arguments}
        if not isinstance(arguments, dict):
            arguments = {}
        try:
            result = spec.handler(**arguments)
            if isinstance(result, (dict, list)):
                return json.dumps(result, ensure_ascii=False, default=str)
            return json.dumps({"ok": True, "result": result}, ensure_ascii=False, default=str)
        except TypeError as e:
            return json.dumps(
                {"ok": False, "error": f"参数错误: {e}", "hint": "请检查工具参数名与类型"},
                ensure_ascii=False,
            )
        except Exception as e:
            return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)


registry = ToolRegistry()
