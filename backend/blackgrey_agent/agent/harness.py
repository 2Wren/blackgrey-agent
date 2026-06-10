from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

from blackgrey_agent.agent.reasoner import decision_signature, reasoner_for
from blackgrey_agent.agent.state import AgentState, AgentStep
from blackgrey_agent.agent.toolbox import AgentToolbox
from blackgrey_agent.models import new_id, utc_now
from blackgrey_agent.storage import SQLiteStore


RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")


class AgentHarness:
    def __init__(
        self,
        store: SQLiteStore,
        config_path: str | Path = "config/sources.json",
        max_steps: int = 10,
        freshness_hours: int | None = None,
    ) -> None:
        self.store = store
        self.toolbox = AgentToolbox(store, config_path)
        self.registry = self.toolbox.registry
        self.max_steps = max_steps
        self.freshness_hours = freshness_hours or int(os.getenv("AGENT_EVIDENCE_FRESHNESS_HOURS", "24"))
        self.reasoner = reasoner_for(self.registry, self.freshness_hours, self.max_steps)

    def run(self, objective: str, history: list[dict[str, Any]] | None = None, run_id: str | None = None) -> dict[str, Any]:
        final_payload: dict[str, Any] = {}
        for event in self.iter_events(objective, history, run_id):
            if event.get("event") == "final":
                final_payload = event.get("run") or {}
        return final_payload

    def iter_events(self, objective: str, history: list[dict[str, Any]] | None = None, run_id: str | None = None):
        state = AgentState(run_id=self._resolve_run_id(run_id), objective=objective, history=history or [])
        final_answer = ""
        final_report: dict[str, Any] = {}
        status = "running"
        started_at = utc_now()
        duplicate_counts: dict[str, int] = {}
        harness_info = {
            "name": "llm-first-agent-harness",
            "freshness_hours": self.freshness_hours,
            "max_steps": self.max_steps,
        }

        yield {
            "event": "run_started",
            "run_id": state.run_id,
            "objective": objective,
            "planner": self.reasoner.name,
            "harness": harness_info,
            "started_at": started_at,
        }

        for index in range(1, self.max_steps + 1):
            decision = self.reasoner.decide(state)
            signature = decision_signature(decision)
            duplicate_counts[signature] = duplicate_counts.get(signature, 0) + 1

            if decision.get("action") == "final":
                final_answer = str(decision.get("final_answer") or final_answer or "Agent 已完成研判。")
                status = "completed"
                state.steps.append(
                    AgentStep(
                        index=index,
                        action="final",
                        status="completed",
                        reason=str(decision.get("reason") or ""),
                        thought_summary=str(decision.get("thought_summary") or ""),
                        decision=decision,
                        finished_at=utc_now(),
                    )
                )
                yield {"event": "step_completed", "step": state.steps[-1].to_dict(), "steps": [step.to_dict() for step in state.steps]}
                break

            tool_name = str(decision.get("tool_name") or "")
            arguments = decision.get("arguments") if isinstance(decision.get("arguments"), dict) else {}
            arguments = self._normalize_tool_arguments(state, tool_name, arguments)
            step = AgentStep(
                index=index,
                action="tool",
                status="running",
                reason=str(decision.get("reason") or ""),
                thought_summary=str(decision.get("thought_summary") or ""),
                tool_name=tool_name,
                arguments=arguments,
                decision=decision,
                started_at=utc_now(),
            )
            yield {"event": "step_started", "step": step.to_dict(), "steps": [*([item.to_dict() for item in state.steps]), step.to_dict()]}
            skipped = None
            if duplicate_counts[signature] > 2:
                skipped = {
                    "status": "skipped",
                    "reason": "duplicate_tool_call_guard",
                    "message": "Harness 检测到相同工具调用重复出现，已跳过执行并要求模型换路或收束。",
                }
            self._execute_step(state, step, observation=skipped)
            if tool_name == "write_risk_report" and step.status == "completed":
                final_report = step.observation
                final_answer = str(step.observation.get("answer") or final_answer)
            yield {"event": "step_completed", "step": step.to_dict(), "steps": [item.to_dict() for item in state.steps]}

        if status == "running":
            force_events: list[dict[str, Any]] = []
            final_report, final_answer = self._force_report(state, lambda step: force_events.append(step.to_dict()))
            for step in force_events:
                yield {"event": "step_completed", "step": step, "steps": self._steps_until(state, step)}
            status = "completed"
        elif not state.called("write_risk_report") or (state.latest("write_risk_report") and not state.called("persist_findings")):
            force_events = []
            forced_report, forced_answer = self._force_report(state, lambda step: force_events.append(step.to_dict()))
            for step in force_events:
                yield {"event": "step_completed", "step": step, "steps": self._steps_until(state, step)}
            if forced_report:
                final_report = forced_report
            if not final_answer or not state.latest("write_risk_report"):
                final_answer = forced_answer

        if not final_report:
            final_report = state.latest("write_risk_report")
        if final_report.get("answer"):
            final_answer = str(final_report.get("answer") or "")
        if not final_answer:
            final_answer = str(final_report.get("answer") or "Agent 已完成研判。")

        payload = {
            "run_id": state.run_id,
            "objective": objective,
            "status": status,
            "planner": self.reasoner.name,
            "harness": harness_info,
            "started_at": started_at,
            "finished_at": utc_now(),
            "answer": final_answer,
            "report": final_report,
            "steps": [step.to_dict() for step in state.steps],
            "tool_specs": self.registry.specs(),
        }
        self.store.save_agent_run(payload)
        yield {"event": "final", "run": payload}

    def _execute_step(self, state: AgentState, step: AgentStep, observation: dict[str, Any] | None = None) -> AgentStep:
        started = time.perf_counter()
        try:
            result = observation if observation is not None else self.registry.run(step.tool_name, step.arguments)
            step.status = "completed"
            step.observation = result
            state.add_observation(step.tool_name, step.arguments, result)
        except Exception as exc:
            step.status = "failed"
            step.error = f"{type(exc).__name__}: {exc}"
            state.observations.append({"tool_name": step.tool_name, "arguments": step.arguments, "error": step.error})
        step.finished_at = utc_now()
        step.latency_ms = int((time.perf_counter() - started) * 1000)
        state.steps.append(step)
        return step

    def _forced_step(self, state: AgentState, tool_name: str, arguments: dict[str, Any], reason: str, thought_summary: str) -> AgentStep:
        return AgentStep(
            index=len(state.steps) + 1,
            action="tool",
            status="running",
            reason=reason,
            thought_summary=thought_summary,
            tool_name=tool_name,
            arguments=arguments,
            decision={"action": "tool", "tool_name": tool_name, "arguments": arguments, "harness_forced": True},
            started_at=utc_now(),
        )

    def _force_report(self, state: AgentState, on_step=None) -> tuple[dict[str, Any], str]:
        report = state.latest("write_risk_report")
        if not report:
            args = self._normalize_tool_arguments(state, "write_risk_report", {"objective": state.objective, "query": state.objective})
            step = self._forced_step(state, "write_risk_report", args, "达到最大步数，Harness 强制生成最终报告。", "运行步数已用尽，需要收束为可交付报告。")
            self._execute_step(state, step)
            report = step.observation if step.status == "completed" else {"status": "failed", "answer": step.error, "error": step.error}
            if on_step:
                on_step(step)

        if not state.called("persist_findings") and report.get("status") != "failed":
            args = {"objective": state.objective, "query": state.objective, "report": report, "run_id": state.run_id}
            step = self._forced_step(state, "persist_findings", args, "最终报告已生成，Harness 补充执行结果落库。", "报告需要持久化，方便后续追问和复盘。")
            self._execute_step(state, step)
            if on_step:
                on_step(step)
        return report, str(report.get("answer") or "Agent 已完成研判。")

    def _normalize_tool_arguments(self, state: AgentState, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        args = dict(arguments or {})
        # 意图识别产出的检索词是全程统一口径：下游工具未显式给 terms 时默认沿用
        intent_terms = [str(item).strip() for item in state.latest("classify_user_intent").get("terms") or [] if str(item).strip()]
        if tool_name in {"inspect_evidence_state", "search_memory", "judge_risk_with_llm", "write_risk_report", "extract_entities_with_llm"} and not args.get("terms") and intent_terms:
            args["terms"] = intent_terms
        if tool_name == "inspect_evidence_state":
            args.setdefault("query", state.objective)
            args.setdefault("freshness_hours", self.freshness_hours)
        if tool_name == "search_memory":
            args.setdefault("query", state.objective)
        if tool_name == "write_risk_report":
            args.setdefault("objective", state.objective)
            args.setdefault("query", args.get("objective") or state.objective)
        if tool_name == "persist_findings":
            args["run_id"] = state.run_id
            args.setdefault("objective", state.objective)
            args.setdefault("query", args.get("objective") or state.objective)
            latest_report = state.latest("write_risk_report")
            if latest_report:
                args["report"] = latest_report
        return args

    @staticmethod
    def _steps_until(state: AgentState, step: dict[str, Any]) -> list[dict[str, Any]]:
        index = int(step.get("index", 0) or 0)
        return [item.to_dict() for item in state.steps if item.index <= index]

    @staticmethod
    def _resolve_run_id(run_id: str | None) -> str:
        value = str(run_id or "").strip()
        if value and RUN_ID_RE.fullmatch(value):
            return value
        return new_id("agent")
