from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from blackgrey_agent.models import RawItem


@dataclass
class CollectRequest:
    source_type: str
    name: str
    target: str = ""
    items: list[dict[str, Any]] = field(default_factory=list)
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class CollectResult:
    source_type: str
    source_name: str
    target: str
    items: list[RawItem]
    status: str = "completed"
    error: str = ""


class Connector(Protocol):
    source_type: str
    display_name: str

    def collect(self, request: CollectRequest) -> CollectResult:
        ...
