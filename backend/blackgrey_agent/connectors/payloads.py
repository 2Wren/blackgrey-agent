from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from blackgrey_agent.connectors.base import CollectRequest


def parse_payload_rows(request: CollectRequest) -> list[dict[str, Any]]:
    if request.items:
        return [item for item in request.items if isinstance(item, dict)]

    path = str(request.options.get("path") or request.options.get("file_path") or "").strip()
    if not path and request.target and not request.target.startswith(("http://", "https://")):
        path = request.target.strip()
    if path:
        file_path = Path(path)
        if file_path.exists() and file_path.is_file():
            return parse_content(file_path.read_text(encoding="utf-8"))

    return parse_content(request.options.get("content", ""))


def parse_content(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, list):
        return [item for item in content if isinstance(item, dict)]
    if isinstance(content, dict):
        return [content]

    text = str(content or "").strip()
    if not text:
        return []

    try:
        payload = json.loads(text)
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            for key in ("messages", "items", "data"):
                rows = payload.get(key)
                if isinstance(rows, list):
                    return [item for item in rows if isinstance(item, dict)]
            return [payload]
    except json.JSONDecodeError:
        pass

    if "," in text and "\n" in text:
        rows = [dict(row) for row in csv.DictReader(io.StringIO(text))]
        if any(any(value for value in row.values()) for row in rows):
            return rows

    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
            if isinstance(payload, dict):
                rows.append(payload)
                continue
        except json.JSONDecodeError:
            pass
        rows.append({"content": line})
    return rows


def first_text(*values: Any) -> str:
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def nested_get(payload: Any, *path: str, default: Any = None) -> Any:
    current = payload
    for key in path:
        if isinstance(current, dict):
            current = current.get(key)
        else:
            return default
    return default if current is None else current
