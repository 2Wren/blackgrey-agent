from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from blackgrey_agent.connectors.base import CollectRequest, CollectResult, Connector
from blackgrey_agent.connectors.goofish import GoofishConnector
from blackgrey_agent.connectors.manual import ManualConnector
from blackgrey_agent.connectors.rss import RSSConnector
from blackgrey_agent.connectors.xhs import XHSConnector
from blackgrey_agent.models import SourceConfig


class ConnectorRegistry:
    def __init__(self) -> None:
        self._connectors: dict[str, Connector] = {}
        for connector in [
            ManualConnector(),
            RSSConnector(),
            GoofishConnector(),
            XHSConnector(),
        ]:
            self.register(connector)

    def register(self, connector: Connector) -> None:
        self._connectors[connector.source_type] = connector

    def specs(self) -> list[dict[str, str]]:
        return [
            {"source_type": source_type, "display_name": connector.display_name}
            for source_type, connector in sorted(self._connectors.items())
        ]

    def collect(self, request: CollectRequest) -> CollectResult:
        connector = self._connectors.get(request.source_type)
        if not connector:
            raise ValueError(f"未注册的数据源插件: {request.source_type}")
        return connector.collect(request)


def load_source_configs(path: str | Path = "config/sources.json") -> list[SourceConfig]:
    file_path = Path(path)
    if not file_path.exists():
        return []
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    rows = payload.get("sources") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []
    configs = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        source_type = str(row.get("source_type") or row.get("type") or "").strip()
        if not source_type:
            continue
        nested_options = row.get("options") if isinstance(row.get("options"), dict) else {}
        extra_options = {
            key: value
            for key, value in row.items()
            if key not in {"id", "source_type", "type", "name", "source_name", "enabled", "target", "url", "path", "options"}
        }
        configs.append(
            SourceConfig(
                id=str(row.get("id") or f"src_{index + 1}"),
                source_type=source_type,
                name=str(row.get("name") or row.get("source_name") or source_type),
                enabled=bool(row.get("enabled", True)),
                target=str(row.get("target") or row.get("url") or row.get("path") or ""),
                options={**nested_options, **extra_options},
            )
        )
    return configs
