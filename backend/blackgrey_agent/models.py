from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def stable_hash(*parts: Any) -> str:
    payload = "\n".join(str(part or "") for part in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_text(text: str) -> str:
    value = (text or "").replace("\u200b", "")
    return re.sub(r"\s+", " ", value).strip()


@dataclass
class RawItem:
    source_type: str
    source_name: str
    content: str
    url: str = ""
    author: str = ""
    published_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        self.content = normalize_text(self.content)
        if not self.id:
            self.id = "raw_" + stable_hash(self.source_type, self.source_name, self.url, self.author, self.content)[:16]
        if not self.created_at:
            self.created_at = utc_now()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class IntelSample:
    raw_id: str
    source_type: str
    source_name: str
    text: str
    fingerprint: str
    risk_types: list[str]
    risk_tags: list[str]
    severity: str
    confidence: float
    summary: str
    evidence: list[str]
    status: str = "active"
    url: str = ""
    author: str = ""
    published_at: str = ""
    id: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            self.id = "sample_" + self.fingerprint[:16]
        if not self.created_at:
            self.created_at = utc_now()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Entity:
    sample_id: str
    entity_type: str
    value: str
    normalized_value: str
    confidence: float = 0.8
    context: str = ""
    id: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            self.id = "ent_" + stable_hash(self.sample_id, self.entity_type, self.normalized_value)[:16]
        if not self.created_at:
            self.created_at = utc_now()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RiskLead:
    title: str
    summary: str
    risk_types: list[str]
    risk_tags: list[str]
    severity: str
    score: float
    sample_ids: list[str]
    entity_ids: list[str]
    status: str = "open"
    id: str = ""
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            self.id = "lead_" + stable_hash(self.title, json.dumps(sorted(self.sample_ids)))[:16]
        if not self.created_at:
            self.created_at = utc_now()
        if not self.updated_at:
            self.updated_at = self.created_at

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SourceConfig:
    id: str
    source_type: str
    name: str
    enabled: bool = True
    target: str = ""
    options: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
    
