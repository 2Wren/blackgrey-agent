from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


ToolHandler = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, name: str, description: str, input_schema: dict[str, Any], handler: ToolHandler) -> None:
        self._tools[name] = ToolSpec(name, description, input_schema, handler)

    def run(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        if name not in self._tools:
            raise ValueError(f"未知工具: {name}")
        return self._tools[name].handler(arguments or {})

    def specs(self) -> list[dict[str, Any]]:
        return [tool.public() for tool in self._tools.values()]

    def names(self) -> list[str]:
        return list(self._tools)
