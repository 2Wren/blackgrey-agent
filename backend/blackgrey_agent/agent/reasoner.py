from __future__ import annotations

import json
from typing import Any

from blackgrey_agent.agent.prompts import AGENT_SYSTEM_PROMPT
from blackgrey_agent.agent.state import AgentState
from blackgrey_agent.tools.analysis import extract_terms, extract_urls
from blackgrey_agent.tools.llm import call_chat_json, llm_enabled
from blackgrey_agent.tools.registry import ToolRegistry


class FallbackReasoner:
    name = "fallback-harness-reasoner"

    def __init__(self, tools: ToolRegistry, freshness_hours: int = 24) -> None:
        self.tools = tools
        self.freshness_hours = freshness_hours

    def decide(self, state: AgentState) -> dict[str, Any]:
        objective = state.objective
        intent = state.latest("classify_user_intent")
        terms = [str(item).strip() for item in intent.get("terms") or [] if str(item).strip()] or extract_terms(objective)
        urls = extract_urls(objective)
        primary = _primary_term(terms, objective)

        if not state.called("classify_user_intent"):
            return _tool(
                "classify_user_intent",
                {"query": objective},
                "先解析用户意图、目标关键词和可能涉及的平台。",
                "需要把自然语言问题转成 Agent 可执行目标。",
            )
        if not state.called("inspect_evidence_state"):
            return _tool(
                "inspect_evidence_state",
                {"query": objective, "terms": terms, "freshness_hours": self.freshness_hours},
                "检查证据库是否已有相关线索，以及是否超过新鲜度阈值。",
                "先确认是否需要新采集，避免直接复述旧数据。",
            )
        if not state.called("inspect_runtime"):
            return _tool("inspect_runtime", {}, "查看运行态、数据源插件和 LLM 状态。", "需要知道有哪些工具和配置源可用。")
        if not state.called("search_memory"):
            return _tool("search_memory", {"query": objective, "terms": terms, "limit": 12}, "检索当前情报库，确认已有证据内容。", "证据状态需要对应到具体样本、线索和实体。")

        evidence_state = state.latest("inspect_evidence_state")
        needs_collection = bool(evidence_state.get("should_collect", True))
        collected = _called_any(state, _collect_tools())

        if urls and not state.called("collect_manual_upload"):
            return _tool("collect_manual_upload", {"links": urls}, "用户问题里包含 URL，作为手动上传线索采集。", "用户显式给出的链接是最高优先级证据。")
        if needs_collection and _mentions_xhs(objective) and not state.called("collect_xhs"):
            return _tool("collect_xhs", {"keyword": primary, "mode": "browser"}, "目标涉及小红书，调用小红书合法会话采集。", "证据不足或过时，需要平台实时搜索。")
        if needs_collection and _mentions_goofish(objective) and not state.called("collect_goofish"):
            return _tool("collect_goofish", {"keyword": primary, "mode": "browser"}, "目标涉及闲鱼，调用闲鱼合法会话采集。", "证据不足或过时，需要平台实时搜索。")

        runtime = state.latest("inspect_runtime")
        if needs_collection and int(runtime.get("enabled_source_count", 0) or 0) > 0 and not state.called("collect_configured_sources"):
            return _tool("collect_configured_sources", {}, "当前证据不足或过时，先遍历已启用配置源。", "配置源是系统声明的可采集边界。")

        if _has_saved_raw_since_pipeline(state):
            return _tool("process_pipeline", {"limit": 200}, "采集后执行清洗、去重和意图分类。", "raw 数据必须结构化后才能进入研判。")
        if state.called("process_pipeline") and not state.called("extract_entities_with_llm"):
            return _tool(
                "extract_entities_with_llm",
                {"query": objective, "terms": terms, "limit": 12, "mode": "auto"},
                "分类后调用实体抽取工具，补齐链接、账号、工具资产、价格和风险特征。",
                "实体抽取应作为独立工具由 Agent 调用，便于观察和复盘。",
            )
        if collected and state.called("process_pipeline") and len(state.calls("search_memory")) < 2:
            return _tool("search_memory", {"query": objective, "terms": terms, "limit": 12}, "处理入库后重新检索，复核新增证据。", "需要用处理后的证据更新判断。")

        latest_evidence_count = _latest_evidence_count(state)
        needs_more_collection = needs_collection and latest_evidence_count == 0
        if needs_more_collection and _should_try_market_sources(objective, terms) and not state.called("collect_xhs"):
            return _tool("collect_xhs", {"keyword": primary, "mode": "browser"}, "当前证据不足，尝试小红书关键词搜索。", "目标适合外部平台扩线。")
        if needs_more_collection and _should_try_market_sources(objective, terms) and not state.called("collect_goofish"):
            return _tool("collect_goofish", {"keyword": primary, "mode": "browser"}, "当前证据不足，尝试闲鱼关键词搜索。", "目标适合交易平台扩线。")

        if collected and not state.called("process_pipeline"):
            return _tool("process_pipeline", {"limit": 200}, "采集后执行清洗、去重和意图分类。", "raw 数据必须结构化后才能进入研判。")
        if not state.called("extract_entities_with_llm") and _latest_evidence_count(state) > 0:
            return _tool(
                "extract_entities_with_llm",
                {"query": objective, "terms": terms, "limit": 12, "mode": "auto"},
                "已有样本证据，调用实体抽取工具补齐可处置实体。",
                "报告前需要先让实体库有账号、链接、资产和风险特征。",
            )
        if collected and len(state.calls("search_memory")) < 2:
            return _tool("search_memory", {"query": objective, "terms": terms, "limit": 12}, "处理入库后重新检索，复核新增证据。", "需要用处理后的证据更新判断。")
        if not state.called("aggregate_leads"):
            return _tool("aggregate_leads", {}, "聚合风险线索，形成可处置对象。", "样本和实体需要合并成线索。")
        if not state.called("judge_risk_with_llm") and _latest_evidence_count(state) > 0 and runtime.get("llm", {}).get("enabled"):
            return _tool("judge_risk_with_llm", {"query": objective, "terms": terms}, "调用 LLM/vLLM 做复杂风险研判。", "已有证据，可以进行语义综合判断。")
        if not state.called("write_risk_report"):
            return _tool("write_risk_report", {"objective": objective, "query": objective, "terms": terms}, "生成结构化风险报告。", "需要把证据、趋势、实体和建议组织成交付物。")
        if not state.called("persist_findings"):
            report = state.latest("write_risk_report")
            return _tool("persist_findings", {"objective": objective, "query": objective, "report": report}, "将本次报告和证据索引落库。", "最终结论需要可追溯、可复盘。")
        report = state.latest("write_risk_report")
        return {
            "action": "final",
            "reason": "报告已生成并完成落库。",
            "thought_summary": "证据处理、报告生成和结果落库已经闭环。",
            "final_answer": report.get("answer") or "Agent 已完成研判。",
        }


class ModelReasoner:
    name = "llm-first-harness-reasoner"

    def __init__(self, tools: ToolRegistry, freshness_hours: int = 24, max_steps: int = 10) -> None:
        self.tools = tools
        self.freshness_hours = freshness_hours
        self.max_steps = max_steps
        self.fallback = FallbackReasoner(tools, freshness_hours)

    def decide(self, state: AgentState) -> dict[str, Any]:
        if not llm_enabled():
            decision = self.fallback.decide(state)
            decision["reasoner_fallback"] = True
            decision["reasoner_error"] = "LLM 未配置，使用稳定兜底 reasoner"
            return decision
        try:
            decision = call_chat_json(
                AGENT_SYSTEM_PROMPT,
                {
                    "run_id": state.run_id,
                    "objective": state.objective,
                    "history_tail": state.history[-6:],
                    "freshness_hours": self.freshness_hours,
                    "max_steps": self.max_steps,
                    "tools": self.tools.specs(),
                    "observations": _compact_observations(state.observations),
                    "executed_tools": [item.get("tool_name") for item in state.observations],
                    "required_output": {
                        "tool": ["action", "tool_name", "arguments", "reason", "thought_summary", "confidence"],
                        "final": ["action", "reason", "thought_summary", "final_answer"],
                    },
                },
            )
            return _normalize_decision(decision, self.tools)
        except Exception as exc:
            decision = self.fallback.decide(state)
            decision["reason"] = f"{decision.get('reason', '')}（LLM 决策失败，已回退稳定 reasoner：{type(exc).__name__}: {exc}）"
            decision["thought_summary"] = decision.get("thought_summary") or "LLM 决策失败，harness 使用兜底路线维持端到端可运行。"
            decision["reasoner_fallback"] = True
            decision["reasoner_error"] = f"{type(exc).__name__}: {exc}"
            return decision


def reasoner_for(tools: ToolRegistry, freshness_hours: int = 24, max_steps: int = 10) -> ModelReasoner:
    return ModelReasoner(tools, freshness_hours, max_steps)


def _normalize_decision(decision: dict[str, Any], tools: ToolRegistry) -> dict[str, Any]:
    action = str(decision.get("action") or "").strip().lower()
    if action == "finish":
        action = "final"
    if action not in {"tool", "final"}:
        raise ValueError("reasoner action must be tool or final")
    normalized = {**decision, "action": action}
    normalized["reason"] = str(normalized.get("reason") or "")
    normalized["thought_summary"] = str(normalized.get("thought_summary") or normalized["reason"] or "")
    if action == "tool":
        tool_name = str(normalized.get("tool_name") or "").strip()
        if tool_name not in tools.names():
            raise ValueError(f"reasoner selected unknown tool: {tool_name}")
        arguments = normalized.get("arguments")
        normalized["tool_name"] = tool_name
        normalized["arguments"] = arguments if isinstance(arguments, dict) else {}
    else:
        normalized["final_answer"] = str(normalized.get("final_answer") or "")
    return normalized


def _tool(name: str, arguments: dict[str, Any], reason: str, thought_summary: str) -> dict[str, Any]:
    return {"action": "tool", "tool_name": name, "arguments": arguments, "reason": reason, "thought_summary": thought_summary, "confidence": 0.65}


def _compact_observations(observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for item in observations[-12:]:
        observation = item.get("observation") or {}
        rows.append(
            {
                "tool_name": item.get("tool_name"),
                "arguments": item.get("arguments"),
                "error": item.get("error", ""),
                "summary": _compact_value(observation),
            }
        )
    return rows


def _compact_value(value: Any, depth: int = 0) -> Any:
    if depth >= 3:
        return _truncate(value)
    if isinstance(value, dict):
        keep = [
            "status",
            "query",
            "terms",
            "intent",
            "platforms",
            "risk_scenarios",
            "freshness",
            "stale",
            "should_collect",
            "suggested_tools",
            "raw_collected",
            "raw_saved",
            "raw_processed",
            "samples_saved",
            "entities_saved",
            "sample_count",
            "lead_count",
            "entity_count",
            "unprocessed_raw_count",
            "enabled_source_count",
            "risk_level",
            "answer",
            "executive_summary",
            "finding_id",
            "error",
        ]
        compact: dict[str, Any] = {}
        for key in keep:
            if key in value:
                compact[key] = _compact_value(value[key], depth + 1)
        for key in ["samples", "leads", "entities", "items", "risk_events", "recommended_actions"]:
            if key in value and key not in compact:
                rows = value.get(key) if isinstance(value.get(key), list) else []
                compact[key] = [_compact_value(row, depth + 1) for row in rows[:4]]
        return compact or {key: _compact_value(val, depth + 1) for key, val in list(value.items())[:8]}
    if isinstance(value, list):
        return [_compact_value(item, depth + 1) for item in value[:6]]
    return _truncate(value)


def _truncate(value: Any) -> Any:
    if isinstance(value, str) and len(value) > 360:
        return value[:360] + "..."
    return value


def _collect_tools() -> set[str]:
    return {"collect_configured_sources", "collect_manual_upload", "collect_rss", "collect_goofish", "collect_xhs"}


def _called_any(state: AgentState, names: set[str]) -> bool:
    return any(state.called(name) for name in names)


def _latest_evidence_count(state: AgentState) -> int:
    search = state.latest("search_memory")
    return int(search.get("sample_count", 0) or 0) + int(search.get("lead_count", 0) or 0) + int(search.get("entity_count", 0) or 0)


def _mentions_goofish(text: str) -> bool:
    lowered = (text or "").lower()
    return "闲鱼" in text or "goofish" in lowered or "xianyu" in lowered


def _mentions_xhs(text: str) -> bool:
    lowered = (text or "").lower()
    return "小红书" in text or "xiaohongshu" in lowered or "xhs" in lowered


def _primary_term(terms: list[str], objective: str) -> str:
    skip = {"闲鱼", "小红书", "goofish", "xianyu", "xhs", "xiaohongshu"}
    for term in terms:
        if term.lower() not in skip and term not in skip:
            return term
    return terms[0] if terms else objective


def _should_try_market_sources(objective: str, terms: list[str]) -> bool:
    text = objective or ""
    if not terms:
        return False
    skip_terms = {"最近", "哪些", "我们", "公司", "外部", "是否", "存在", "情况", "帮我", "生成", "本周", "风险", "摘要"}
    if all(term in skip_terms for term in terms):
        return False
    scenario_hints = ["线索", "假货", "仿品", "账号", "交易", "泄露", "数据", "引流", "作弊", "刷单", "工具", "黑产", "灰产", "品牌"]
    return any(hint in text for hint in scenario_hints)


def _has_saved_raw_since_pipeline(state: AgentState) -> bool:
    if state.called("process_pipeline"):
        return False
    for item in reversed(state.observations):
        tool_name = item.get("tool_name")
        if tool_name == "process_pipeline":
            return False
        if tool_name not in _collect_tools():
            continue
        observation = item.get("observation") or {}
        if int(observation.get("raw_saved", 0) or 0) > 0:
            return True
        children = observation.get("results") if isinstance(observation.get("results"), list) else []
        if any(int(child.get("raw_saved", 0) or 0) > 0 for child in children):
            return True
    return False


def decision_signature(decision: dict[str, Any]) -> str:
    return json.dumps(
        {
            "action": decision.get("action"),
            "tool_name": decision.get("tool_name"),
            "arguments": decision.get("arguments") or {},
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
