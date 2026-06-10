from __future__ import annotations

import json
import os
from typing import Any
from urllib.request import Request, urlopen


def llm_enabled() -> bool:
    return bool((_api_key()) and (_base_url()))


def llm_status() -> dict[str, Any]:
    return {
        "enabled": llm_enabled(),
        "base_url": _base_url(),
        "chat_completions_url": _chat_completions_url(),
        "model": _model(),
        "api_key_configured": bool(_api_key()),
    }


def call_chat_json(system: str, user_payload: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    if not llm_enabled():
        raise RuntimeError("未配置 OpenAI-compatible LLM/vLLM 接口")
    body = {
        "model": _model(),
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
    }
    req = Request(
        _chat_completions_url(),
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=timeout or float(os.getenv("AGENT_TIMEOUT", "20"))) as response:
        payload = json.loads(response.read().decode("utf-8"))
    content = payload["choices"][0]["message"]["content"]
    return _parse_json(content)


def _parse_json(content: str) -> dict[str, Any]:
    try:
        value = json.loads(content)
    except json.JSONDecodeError:
        start = content.find("{")
        end = content.rfind("}")
        if start < 0 or end < start:
            raise
        value = json.loads(content[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("LLM response must be JSON object")
    return value


def _base_url() -> str:
    return os.getenv("AGENT_BASE_URL") or os.getenv("LLM_BASE_URL") or os.getenv("OPENAI_BASE_URL") or ""


def _api_key() -> str:
    return os.getenv("AGENT_API_KEY") or os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or ""


def _model() -> str:
    return os.getenv("AGENT_MODEL") or os.getenv("LLM_MODEL") or os.getenv("OPENAI_MODEL") or "gpt-4.1-mini"


def _chat_completions_url() -> str:
    base_url = _base_url().rstrip("/")
    if not base_url:
        return ""
    if base_url.endswith("/chat/completions"):
        return base_url
    if base_url.endswith("/v1"):
        return f"{base_url}/chat/completions"
    return f"{base_url}/v1/chat/completions"


def test_llm_connection() -> dict[str, Any]:
    if not llm_enabled():
        return {"status": "disabled", "message": "未配置 AGENT_BASE_URL / AGENT_API_KEY", "llm": llm_status()}
    try:
        result = call_chat_json(
            "你是连通性测试助手。只输出 JSON。",
            {"task": "返回 {\"ok\": true, \"message\": \"pong\"}"},
            timeout=min(float(os.getenv("AGENT_TIMEOUT", "20")), 12),
        )
        return {"status": "ok", "result": result, "llm": llm_status()}
    except Exception as exc:
        return {"status": "failed", "error": f"{type(exc).__name__}: {exc}", "llm": llm_status()}
