from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from blackgrey_agent.models import utc_now


@dataclass
class AgentStep:
    index: int
    action: str
    status: str
    reason: str = ""
    thought_summary: str = ""
    tool_name: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    observation: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    decision: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    started_at: str = ""
    finished_at: str = ""

    def __post_init__(self) -> None:
        if not self.started_at:
            self.started_at = utc_now()
        if not self.finished_at:
            self.finished_at = self.started_at

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentState:
    run_id: str
    objective: str
    history: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    steps: list[AgentStep] = field(default_factory=list)

    def add_observation(self, tool_name: str, arguments: dict[str, Any], observation: dict[str, Any]) -> None:
        self.observations.append({"tool_name": tool_name, "arguments": arguments, "observation": observation})

    def called(self, tool_name: str) -> bool:
        return any(item.get("tool_name") == tool_name for item in self.observations)

    def calls(self, tool_name: str) -> list[dict[str, Any]]:
        return [item for item in self.observations if item.get("tool_name") == tool_name]

    def latest(self, tool_name: str) -> dict[str, Any]:
        for item in reversed(self.observations):
            if item.get("tool_name") == tool_name:
                return item.get("observation") or {}
        return {}
