from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from blackgrey_agent.models import Entity, IntelSample, RawItem, RiskLead, utc_now


class SQLiteStore:
    def __init__(self, path: str | Path = "data/blackgrey.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        # app 与 worker 两个进程会同时读写同一个库，WAL + busy_timeout 避免 database is locked
        conn.execute("pragma journal_mode=WAL")
        conn.execute("pragma busy_timeout=10000")
        return conn

    def init(self) -> None:
        with self.connect() as conn:
            self._drop_legacy_tables(conn)
            conn.executescript(
                """
                create table if not exists raw_items (
                    id text primary key,
                    source_type text not null,
                    source_name text not null,
                    content text not null,
                    url text default '',
                    author text default '',
                    published_at text default '',
                    metadata_json text not null,
                    created_at text not null,
                    processed_at text default ''
                );
                create table if not exists intel_samples (
                    id text primary key,
                    raw_id text not null,
                    source_type text not null,
                    source_name text not null,
                    text text not null,
                    fingerprint text unique not null,
                    risk_types_json text not null,
                    risk_tags_json text not null,
                    severity text not null,
                    confidence real not null,
                    summary text not null,
                    evidence_json text not null,
                    status text not null,
                    url text default '',
                    author text default '',
                    published_at text default '',
                    created_at text not null
                );
                create table if not exists entities (
                    id text primary key,
                    sample_id text not null,
                    entity_type text not null,
                    value text not null,
                    normalized_value text not null,
                    confidence real not null,
                    context text default '',
                    created_at text not null
                );
                create table if not exists sample_artifacts (
                    id text primary key,
                    sample_id text not null,
                    raw_id text default '',
                    artifact_type text not null,
                    path text not null,
                    url text default '',
                    source_url text default '',
                    title text default '',
                    metadata_json text not null,
                    created_at text not null
                );
                create table if not exists risk_leads (
                    id text primary key,
                    title text not null,
                    summary text not null,
                    risk_types_json text not null,
                    risk_tags_json text not null,
                    severity text not null,
                    score real not null,
                    sample_ids_json text not null,
                    entity_ids_json text not null,
                    status text not null,
                    created_at text not null,
                    updated_at text not null
                );
                create table if not exists source_runs (
                    id text primary key,
                    source_type text not null,
                    source_name text not null,
                    target text default '',
                    status text not null,
                    raw_count integer not null,
                    error text default '',
                    created_at text not null
                );
                create table if not exists agent_runs (
                    id text primary key,
                    objective text not null,
                    status text not null,
                    planner text not null,
                    answer text default '',
                    report_json text not null,
                    steps_json text not null,
                    created_at text not null,
                    updated_at text not null
                );
                create table if not exists agent_findings (
                    id text primary key,
                    run_id text default '',
                    objective text not null,
                    query text not null,
                    risk_level text not null,
                    summary text not null,
                    report_json text not null,
                    evidence_json text not null,
                    created_at text not null
                );
                """
            )
            self._migrate_raw_processed(conn)

    def _migrate_raw_processed(self, conn: sqlite3.Connection) -> None:
        columns = {row[1] for row in conn.execute("pragma table_info(raw_items)").fetchall()}
        if "processed_at" in columns:
            return
        conn.execute("alter table raw_items add column processed_at text default ''")
        # 存量库：已经产出样本的 raw 视为已处理，避免迁移后被重复分析
        conn.execute(
            "update raw_items set processed_at = ? where id in (select raw_id from intel_samples)",
            (utc_now(),),
        )

    def _drop_legacy_tables(self, conn: sqlite3.Connection) -> None:
        expected = {
            "raw_items": {"id", "source_type", "source_name", "content", "metadata_json", "created_at"},
            "entities": {"id", "sample_id", "entity_type", "normalized_value", "created_at"},
            "sample_artifacts": {"id", "sample_id", "artifact_type", "path", "metadata_json", "created_at"},
            "risk_leads": {"id", "title", "risk_types_json", "sample_ids_json", "updated_at"},
            "agent_runs": {"id", "objective", "planner", "steps_json", "updated_at"},
        }
        stale = False
        for table, columns in expected.items():
            row = conn.execute("select name from sqlite_master where type='table' and name=?", (table,)).fetchone()
            if not row:
                continue
            existing = {item[1] for item in conn.execute(f"pragma table_info({table})").fetchall()}
            if not columns.issubset(existing):
                stale = True
                break
        if not stale:
            return
        for table in ["raw_items", "intel_samples", "entities", "sample_artifacts", "risk_leads", "source_runs", "agent_runs", "tool_events"]:
            conn.execute(f"drop table if exists {table}")

    def save_raw_items(self, items: list[RawItem]) -> int:
        count = 0
        with self.connect() as conn:
            for item in items:
                before = conn.total_changes
                conn.execute(
                    """
                    insert or ignore into raw_items
                    (id, source_type, source_name, content, url, author, published_at, metadata_json, created_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.id,
                        item.source_type,
                        item.source_name,
                        item.content,
                        item.url,
                        item.author,
                        item.published_at,
                        _json(item.metadata),
                        item.created_at,
                    ),
                )
                if conn.total_changes > before:
                    count += 1
        return count

    def raw_items(self, limit: int = 500) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("select * from raw_items order by created_at desc limit ?", (limit,)).fetchall()
        return [_row_raw(row) for row in rows]

    def unanalyzed_raw_items(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "select * from raw_items where processed_at = '' order by created_at asc limit ?",
                (limit,),
            ).fetchall()
        return [_row_raw(row) for row in rows]

    def mark_raw_items_processed(self, raw_ids: list[str]) -> int:
        ids = [str(item) for item in raw_ids if item]
        if not ids:
            return 0
        now = utc_now()
        with self.connect() as conn:
            placeholders = ",".join("?" for _ in ids)
            cursor = conn.execute(f"update raw_items set processed_at = ? where id in ({placeholders})", [now, *ids])
        return int(cursor.rowcount or 0)

    def save_samples(self, samples: list[IntelSample], entities: list[Entity]) -> dict[str, int]:
        sample_count = 0
        entity_count = 0
        with self.connect() as conn:
            for sample in samples:
                before = conn.total_changes
                conn.execute(
                    """
                    insert or ignore into intel_samples
                    (id, raw_id, source_type, source_name, text, fingerprint, risk_types_json, risk_tags_json,
                     severity, confidence, summary, evidence_json, status, url, author, published_at, created_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sample.id,
                        sample.raw_id,
                        sample.source_type,
                        sample.source_name,
                        sample.text,
                        sample.fingerprint,
                        _json(sample.risk_types),
                        _json(sample.risk_tags),
                        sample.severity,
                        sample.confidence,
                        sample.summary,
                        _json(sample.evidence),
                        sample.status,
                        sample.url,
                        sample.author,
                        sample.published_at,
                        sample.created_at,
                    ),
                )
                if conn.total_changes > before:
                    sample_count += 1
            for entity in entities:
                before = conn.total_changes
                conn.execute(
                    """
                    insert or ignore into entities
                    (id, sample_id, entity_type, value, normalized_value, confidence, context, created_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entity.id,
                        entity.sample_id,
                        entity.entity_type,
                        entity.value,
                        entity.normalized_value,
                        entity.confidence,
                        entity.context,
                        entity.created_at,
                    ),
                )
                if conn.total_changes > before:
                    entity_count += 1
        return {"samples": sample_count, "entities": entity_count}

    def samples(self, limit: int = 500) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("select * from intel_samples order by created_at desc limit ?", (limit,)).fetchall()
        samples = [_row_sample(row) for row in rows]
        self._attach_artifacts(samples)
        return samples

    def save_sample_artifacts(self, artifacts: list[dict[str, Any]]) -> int:
        count = 0
        with self.connect() as conn:
            for artifact in artifacts:
                before = conn.total_changes
                conn.execute(
                    """
                    insert or ignore into sample_artifacts
                    (id, sample_id, raw_id, artifact_type, path, url, source_url, title, metadata_json, created_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        artifact["id"],
                        artifact["sample_id"],
                        artifact.get("raw_id", ""),
                        artifact["artifact_type"],
                        artifact["path"],
                        artifact.get("url", ""),
                        artifact.get("source_url", ""),
                        artifact.get("title", ""),
                        _json(artifact.get("metadata", {})),
                        artifact.get("created_at") or utc_now(),
                    ),
                )
                if conn.total_changes > before:
                    count += 1
        return count

    def sample_artifacts(self, sample_ids: list[str] | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if sample_ids:
                placeholders = ",".join("?" for _ in sample_ids)
                rows = conn.execute(
                    f"select * from sample_artifacts where sample_id in ({placeholders}) order by created_at desc limit ?",
                    [*sample_ids, limit],
                ).fetchall()
            else:
                rows = conn.execute("select * from sample_artifacts order by created_at desc limit ?", (limit,)).fetchall()
        return [_row_artifact(row) for row in rows]

    def _attach_artifacts(self, samples: list[dict[str, Any]]) -> None:
        sample_ids = [str(item.get("id") or "") for item in samples if item.get("id")]
        if not sample_ids:
            return
        artifacts_by_sample: dict[str, list[dict[str, Any]]] = {}
        for artifact in self.sample_artifacts(sample_ids, limit=max(1000, len(sample_ids) * 8)):
            artifacts_by_sample.setdefault(str(artifact.get("sample_id") or ""), []).append(artifact)
        for sample in samples:
            artifacts = artifacts_by_sample.get(str(sample.get("id") or ""), [])
            sample["artifacts"] = artifacts
            screenshots = [item for item in artifacts if item.get("artifact_type") in {"screenshot", "image"}]
            sample["screenshot_url"] = screenshots[0].get("url") if screenshots else ""
            sample["screenshot_path"] = screenshots[0].get("path") if screenshots else ""

    def entities(self, limit: int = 1000) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("select * from entities order by created_at desc limit ?", (limit,)).fetchall()
        return [_row_entity(row) for row in rows]

    def replace_leads(self, leads: list[RiskLead]) -> None:
        with self.connect() as conn:
            conn.execute("delete from risk_leads")
            for lead in leads:
                conn.execute(
                    """
                    insert into risk_leads
                    (id, title, summary, risk_types_json, risk_tags_json, severity, score,
                     sample_ids_json, entity_ids_json, status, created_at, updated_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lead.id,
                        lead.title,
                        lead.summary,
                        _json(lead.risk_types),
                        _json(lead.risk_tags),
                        lead.severity,
                        lead.score,
                        _json(lead.sample_ids),
                        _json(lead.entity_ids),
                        lead.status,
                        lead.created_at,
                        lead.updated_at,
                    ),
                )

    def leads(self, limit: int = 300) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("select * from risk_leads order by score desc, updated_at desc limit ?", (limit,)).fetchall()
        return [_row_lead(row) for row in rows]

    def save_source_run(self, run: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                insert into source_runs
                (id, source_type, source_name, target, status, raw_count, error, created_at)
                values (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run["id"],
                    run["source_type"],
                    run["source_name"],
                    run.get("target", ""),
                    run["status"],
                    int(run.get("raw_count", 0)),
                    run.get("error", ""),
                    run.get("created_at") or utc_now(),
                ),
            )

    def source_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("select * from source_runs order by created_at desc limit ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def save_agent_run(self, payload: dict[str, Any]) -> None:
        now = utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                insert or replace into agent_runs
                (id, objective, status, planner, answer, report_json, steps_json, created_at, updated_at)
                values (?, coalesce((select objective from agent_runs where id = ?), ?), ?, ?, ?, ?, ?, coalesce((select created_at from agent_runs where id = ?), ?), ?)
                """,
                (
                    payload["run_id"],
                    payload["run_id"],
                    payload["objective"],
                    payload["status"],
                    payload["planner"],
                    payload.get("answer", ""),
                    _json(payload.get("report") or {}),
                    _json(payload.get("steps") or []),
                    payload["run_id"],
                    payload.get("started_at") or now,
                    payload.get("finished_at") or now,
                ),
            )

    def agent_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("select * from agent_runs order by updated_at desc limit ?", (limit,)).fetchall()
        return [
            {
                "run_id": row["id"],
                "objective": row["objective"],
                "status": row["status"],
                "planner": row["planner"],
                "answer": row["answer"],
                "report": _loads(row["report_json"], {}),
                "steps": _loads(row["steps_json"], []),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def delete_agent_run(self, run_id: str) -> dict[str, int]:
        with self.connect() as conn:
            run_deleted = conn.execute("delete from agent_runs where id = ?", (run_id,)).rowcount
            findings_deleted = conn.execute("delete from agent_findings where run_id = ?", (run_id,)).rowcount
        return {
            "agent_runs": int(run_deleted or 0),
            "agent_findings": int(findings_deleted or 0),
        }

    def save_agent_finding(self, finding: dict[str, Any]) -> None:
        run_id = str(finding.get("run_id") or "")
        with self.connect() as conn:
            if run_id:
                conn.execute("delete from agent_findings where run_id = ? and id <> ?", (run_id, finding["id"]))
            conn.execute(
                """
                insert or replace into agent_findings
                (id, run_id, objective, query, risk_level, summary, report_json, evidence_json, created_at)
                values (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    finding["id"],
                    run_id,
                    finding["objective"],
                    finding["query"],
                    finding.get("risk_level", "none"),
                    finding.get("summary", ""),
                    _json(finding.get("report") or {}),
                    _json(finding.get("evidence") or {}),
                    finding.get("created_at") or utc_now(),
                ),
            )

    def agent_findings(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("select * from agent_findings order by created_at desc limit ?", (limit,)).fetchall()
        return [
            {
                "id": row["id"],
                "run_id": row["run_id"],
                "objective": row["objective"],
                "query": row["query"],
                "risk_level": row["risk_level"],
                "summary": row["summary"],
                "report": _loads(row["report_json"], {}),
                "evidence": _loads(row["evidence_json"], {}),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def dashboard(self) -> dict[str, Any]:
        samples = self.samples(500)
        entities = self.entities(1000)
        leads = self.leads(300)
        raw = self.raw_items(500)
        source_runs = self.source_runs(50)
        findings = self.agent_findings(50)
        high_risk = [item for item in samples if item["severity"] in {"high", "critical"}]
        return {
            "stats": {
                "raw_count": len(raw),
                "sample_count": len(samples),
                "entity_count": len(entities),
                "lead_count": len(leads),
                "finding_count": len(findings),
                "high_risk_count": len(high_risk),
                "source_run_count": len(source_runs),
            },
            "raw_items": raw[:80],
            "samples": samples[:120],
            "entities": entities[:160],
            "leads": leads[:80],
            "source_runs": source_runs,
            "findings": findings,
        }


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(value: str, fallback: Any) -> Any:
    try:
        return json.loads(value or "")
    except json.JSONDecodeError:
        return fallback


def _row_raw(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["metadata"] = _loads(item.pop("metadata_json", "{}"), {})
    return item


def _row_sample(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["risk_types"] = _loads(item.pop("risk_types_json", "[]"), [])
    item["risk_tags"] = _loads(item.pop("risk_tags_json", "[]"), [])
    item["evidence"] = _loads(item.pop("evidence_json", "[]"), [])
    return item


def _row_entity(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def _row_artifact(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["metadata"] = _loads(item.pop("metadata_json", "{}"), {})
    return item


def _row_lead(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["risk_types"] = _loads(item.pop("risk_types_json", "[]"), [])
    item["risk_tags"] = _loads(item.pop("risk_tags_json", "[]"), [])
    item["sample_ids"] = _loads(item.pop("sample_ids_json", "[]"), [])
    item["entity_ids"] = _loads(item.pop("entity_ids_json", "[]"), [])
    return item
