from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from blackgrey_agent.agent import AgentHarness, AgentToolbox
from blackgrey_agent.browser_auth import AUTH_MANAGER
from blackgrey_agent.connectors import CollectRequest, ConnectorRegistry, load_source_configs
from blackgrey_agent.storage import SQLiteStore
from blackgrey_agent.tools.llm import llm_status, test_llm_connection


DATA_PATH = Path(os.getenv("BLACKGREY_DB", "data/blackgrey.db"))
SOURCE_CONFIG_PATH = Path(os.getenv("SOURCE_CONFIG_PATH", "config/sources.json"))
STORE = SQLiteStore(DATA_PATH)


app = FastAPI(title="黑灰产情报分析 Agent", version="1.0.0")


class AgentChatPayload(BaseModel):
    message: str
    run_id: str = ""
    history: list[dict[str, Any]] = []
    max_steps: int | None = None


class CollectPayload(BaseModel):
    source_type: str
    name: str = ""
    target: str = ""
    items: list[dict[str, Any]] = []
    options: dict[str, Any] = {}
    process: bool = True


class BrowserAuthPayload(BaseModel):
    platform: str
    cookie: str = ""


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/system")
def system() -> dict[str, Any]:
    toolbox = AgentToolbox(STORE, SOURCE_CONFIG_PATH)
    return {
        "status": "ok",
        "mode": "agent-harness",
        "db": str(DATA_PATH),
        "config": str(SOURCE_CONFIG_PATH),
        "llm": llm_status(),
        "connectors": ConnectorRegistry().specs(),
        "source_configs": [config.to_dict() for config in load_source_configs(SOURCE_CONFIG_PATH)],
        "tools": toolbox.registry.specs(),
        "stats": STORE.dashboard()["stats"],
    }


@app.get("/api/llm/test")
def llm_test() -> dict[str, Any]:
    return test_llm_connection()


@app.get("/api/dashboard")
def dashboard() -> dict[str, Any]:
    return STORE.dashboard()


@app.get("/api/agent/tools")
def agent_tools() -> dict[str, Any]:
    return {"items": AgentToolbox(STORE, SOURCE_CONFIG_PATH).registry.specs()}


@app.get("/api/agent/runs")
def agent_runs() -> dict[str, Any]:
    return {"items": STORE.agent_runs()}


@app.delete("/api/agent/runs/{run_id}")
def delete_agent_run(run_id: str) -> dict[str, Any]:
    deleted = STORE.delete_agent_run(run_id)
    if deleted["agent_runs"] <= 0:
        raise HTTPException(status_code=404, detail="历史报告不存在")
    return {"status": "deleted", "run_id": run_id, "deleted": deleted}


@app.post("/api/agent/chat")
def agent_chat(payload: AgentChatPayload) -> dict[str, Any]:
    message = payload.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="message 不能为空")
    max_steps = payload.max_steps or int(os.getenv("AGENT_MAX_STEPS", "12"))
    return AgentHarness(STORE, SOURCE_CONFIG_PATH, max_steps=max_steps).run(message, payload.history, payload.run_id)


@app.post("/api/agent/chat/stream")
def agent_chat_stream(payload: AgentChatPayload) -> StreamingResponse:
    message = payload.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="message 不能为空")
    max_steps = payload.max_steps or int(os.getenv("AGENT_MAX_STEPS", "12"))

    def events():
        try:
            harness = AgentHarness(STORE, SOURCE_CONFIG_PATH, max_steps=max_steps)
            for event in harness.iter_events(message, payload.history, payload.run_id):
                yield _sse(event.get("event", "message"), event)
        except Exception as exc:
            yield _sse("error", {"event": "error", "error": f"{type(exc).__name__}: {exc}"})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/sources/collect")
def collect_source(payload: CollectPayload) -> dict[str, Any]:
    name = payload.name or payload.source_type
    request = CollectRequest(payload.source_type, name, payload.target, payload.items, payload.options)
    toolbox = AgentToolbox(STORE, SOURCE_CONFIG_PATH)
    result = toolbox.collect(request)
    pipeline = toolbox.process_pipeline({"limit": 200}) if payload.process else None
    leads = toolbox.aggregate_leads({}) if payload.process else None
    return {"collect": result, "pipeline": pipeline, "leads": leads, "dashboard": STORE.dashboard()}


@app.post("/api/pipeline/process")
def process_pipeline() -> dict[str, Any]:
    toolbox = AgentToolbox(STORE, SOURCE_CONFIG_PATH)
    pipeline = toolbox.process_pipeline({"limit": 500})
    leads = toolbox.aggregate_leads({})
    return {"pipeline": pipeline, "leads": leads, "dashboard": STORE.dashboard()}


@app.get("/api/sources/configs")
def source_configs() -> dict[str, Any]:
    return {"items": [config.to_dict() for config in load_source_configs(SOURCE_CONFIG_PATH)]}


@app.get("/api/browser-auth/status")
def browser_auth_status(platform: str | None = None) -> dict[str, Any]:
    return {"items": AUTH_MANAGER.status(platform)}


@app.post("/api/browser-auth/start")
def browser_auth_start(payload: BrowserAuthPayload) -> dict[str, Any]:
    try:
        return AUTH_MANAGER.start(payload.platform)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/browser-auth/complete")
def browser_auth_complete(payload: BrowserAuthPayload) -> dict[str, Any]:
    try:
        return AUTH_MANAGER.complete(payload.platform)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/browser-auth/cookie")
def browser_auth_cookie(payload: BrowserAuthPayload) -> dict[str, Any]:
    try:
        return AUTH_MANAGER.save_cookie(payload.platform, payload.cookie)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/browser-auth/clear")
def browser_auth_clear(payload: BrowserAuthPayload) -> dict[str, Any]:
    try:
        return AUTH_MANAGER.clear(payload.platform)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/export/samples.jsonl")
def export_samples() -> Response:
    rows = STORE.samples(10000)
    text = "\n".join(_json_line(row) for row in rows)
    return Response(text + ("\n" if text else ""), media_type="application/x-ndjson; charset=utf-8")


def _json_line(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


def _sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


public_dir = Path(__file__).resolve().parents[1] / "public"
artifact_dir = DATA_PATH.parent / "artifacts"
artifact_dir.mkdir(parents=True, exist_ok=True)
app.mount("/artifacts", StaticFiles(directory=artifact_dir), name="artifacts")
if public_dir.exists():
    app.mount("/", StaticFiles(directory=public_dir, html=True), name="public")
