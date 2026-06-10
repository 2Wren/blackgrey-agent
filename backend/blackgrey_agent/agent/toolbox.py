from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from blackgrey_agent.agent.prompts import ENTITY_EXTRACTION_PROMPT, INTENT_CLASSIFY_PROMPT, RISK_JUDGE_PROMPT
from blackgrey_agent.connectors import CollectRequest, ConnectorRegistry, load_source_configs
from blackgrey_agent.models import Entity, RawItem, new_id, stable_hash, utc_now
from blackgrey_agent.storage import SQLiteStore
from blackgrey_agent.tools import analyze_raw_batch, build_leads, extract_terms, extract_urls, llm_status, search_items
from blackgrey_agent.tools.analysis import extract_structured_entities, max_severity, normalize_entity, risk_label, severity_rank
from blackgrey_agent.tools.llm import call_chat_json, llm_enabled
from blackgrey_agent.tools.registry import ToolRegistry


SCENARIO_RULES = {
    "fraud": ["诈骗", "返利", "垫付", "带单", "投资", "资金盘", "高收益"],
    "traffic_diversion": ["引流", "加V", "加v", "微信", "私聊", "进群", "跳转", "tg", "telegram"],
    "cheating": ["作弊", "刷单", "补量", "拉新", "接任务", "众包", "返佣", "控评", "刷量"],
    "tool_trade": ["工具", "脚本", "群控", "外挂", "协议", "自动化", "源码"],
    "account_trade": ["账号", "实名号", "老号", "白号", "号商", "买卖账号"],
    "data_trade": ["泄露", "数据", "料子", "名单", "手机号", "身份证", "数据包"],
    "code_farm": ["接码", "猫池", "卡商", "养号"],
    "recruiting": ["招代理", "招募", "收徒", "招兼职", "日结"],
    "brand_abuse": ["仿品", "假货", "品牌", "侵权", "低价同款"],
}

_KNOWN_PLATFORMS = {"xhs", "goofish", "rss", "manual_upload"}
_INTENT_LABELS = {"evidence_discovery", "trend_analysis", "response_advice", "risk_intelligence_analysis"}


class AgentToolbox:
    def __init__(self, store: SQLiteStore, config_path: str | Path = "config/sources.json") -> None:
        self.store = store
        self.config_path = Path(config_path)
        self.connectors = ConnectorRegistry()
        self.registry = ToolRegistry()
        self._register()

    def _register(self) -> None:
        self.registry.register("inspect_runtime", "查看 Agent 运行态、数据源插件、配置源、LLM 状态和数据规模。", {"type": "object", "properties": {}}, self.inspect_runtime)
        self.registry.register(
            "classify_user_intent",
            "把用户自然语言问题解析为目标关键词、平台 hint、风险场景和采集建议。",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "business_context": {"type": "object"},
                },
                "required": ["query"],
            },
            self.classify_user_intent,
        )
        self.registry.register(
            "inspect_evidence_state",
            "检查当前证据库对目标的覆盖情况、新鲜度、未处理 raw 和下一步建议。默认 24 小时内证据才算新鲜。",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "terms": {"type": "array", "items": {"type": "string"}},
                    "freshness_hours": {"type": "integer"},
                },
                "required": ["query"],
            },
            self.inspect_evidence_state,
        )
        self.registry.register(
            "search_memory",
            "按关键词检索已入库样本、实体和风险线索。",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "terms": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer"},
                },
            },
            self.search_memory,
        )
        self.registry.register("collect_rss", "采集论坛 RSS/Atom 订阅源。", {"type": "object", "properties": {"feeds": {"type": "array", "items": {"type": "string"}}}}, self.collect_rss)
        self.registry.register(
            "collect_manual_upload",
            "采集运营手动上传的文字、链接和图片线索。",
            {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "links": {"type": "array", "items": {"type": "string"}},
                    "images": {"type": "array", "items": {"type": "object"}},
                },
            },
            self.collect_manual_upload,
        )
        self.registry.register(
            "collect_goofish",
            "采集闲鱼数据源。支持关键词、商品链接、运营导入内容；配置 mode=browser 且提供 storage_state/cookie 时可实时搜索。",
            {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string"},
                    "target": {"type": "string"},
                    "items": {"type": "array"},
                    "content": {"type": "string"},
                    "mode": {"type": "string"},
                    "path": {"type": "string"},
                    "max_pages": {"type": "integer"},
                },
            },
            self.collect_goofish,
        )
        self.registry.register(
            "collect_xhs",
            "采集小红书数据源。支持关键词、公开笔记链接、运营导入内容或用户提供 Cookie 的公开页面请求，不内置签名逆向。",
            {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string"},
                    "target": {"type": "string"},
                    "items": {"type": "array"},
                    "content": {"type": "string"},
                    "path": {"type": "string"},
                },
            },
            self.collect_xhs,
        )
        self.registry.register("collect_configured_sources", "遍历 config/sources.json 中启用的数据源插件并采集。", {"type": "object", "properties": {}}, self.collect_configured_sources)
        self.registry.register("process_pipeline", "处理未分析 raw_items，执行清洗、去重和意图分类；实体可由 extract_entities_with_llm 工具补强。", {"type": "object", "properties": {"limit": {"type": "integer"}}}, self.process_pipeline)
        self.registry.register(
            "extract_entities_with_llm",
            "对已入库样本进行实体抽取并落库。优先让 LLM/vLLM 抽复杂实体，同时用规则补充来源链接、卖家、商品 ID、价格等结构实体。",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "terms": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer"},
                    "mode": {"type": "string", "enum": ["auto", "llm", "rules"]},
                },
            },
            self.extract_entities_with_llm,
        )
        self.registry.register("aggregate_leads", "基于样本和实体聚合风险线索。", {"type": "object", "properties": {}}, self.aggregate_leads)
        self.registry.register("judge_risk_with_llm", "使用 OpenAI-compatible LLM/vLLM 对证据做复杂研判。", {"type": "object", "properties": {"query": {"type": "string"}, "terms": {"type": "array", "items": {"type": "string"}}}}, self.judge_risk_with_llm)
        self.registry.register("write_risk_report", "生成最终风险报告。", {"type": "object", "properties": {"objective": {"type": "string"}, "query": {"type": "string"}, "terms": {"type": "array", "items": {"type": "string"}}}, "required": ["objective"]}, self.write_risk_report)
        self.registry.register(
            "persist_findings",
            "把本次风险报告、证据索引和处置建议持久化为可复盘的研判结果。",
            {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "objective": {"type": "string"},
                    "query": {"type": "string"},
                    "report": {"type": "object"},
                },
                "required": ["objective"],
            },
            self.persist_findings,
        )

    def inspect_runtime(self, _: dict[str, Any]) -> dict[str, Any]:
        configs = load_source_configs(self.config_path)
        dashboard = self.store.dashboard()
        return {
            "status": "ok",
            "stats": dashboard["stats"],
            "connectors": self.connectors.specs(),
            "source_configs": [config.to_dict() for config in configs],
            "enabled_source_count": len([item for item in configs if item.enabled]),
            "llm": llm_status(),
            "tool_count": len(self.registry.names()),
        }

    def classify_user_intent(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        business_context = args.get("business_context") if isinstance(args.get("business_context"), dict) else {}
        terms = [str(item).strip() for item in args.get("terms") or [] if str(item).strip()] or extract_terms(query)
        urls = extract_urls(query)
        platforms = _platform_hints(query)
        risk_scenarios = _scenario_hints(query)
        intent = _intent_label(query)
        intent_source = "rules"
        llm_error = ""
        if llm_enabled():
            try:
                llm = call_chat_json(INTENT_CLASSIFY_PROMPT, {"query": query, "business_context": business_context, "rule_terms": terms})
                llm_terms = [str(item).strip() for item in llm.get("terms") or [] if str(item).strip()]
                if llm_terms:
                    terms = _dedupe_strings(llm_terms + terms)[:8]
                llm_platforms = [item for item in (str(value).strip() for value in llm.get("platforms") or []) if item in _KNOWN_PLATFORMS]
                if llm_platforms:
                    platforms = _dedupe_strings(llm_platforms + platforms)
                llm_scenarios = [item for item in (str(value).strip() for value in llm.get("risk_scenarios") or []) if item in SCENARIO_RULES]
                if llm_scenarios:
                    risk_scenarios = llm_scenarios
                llm_intent = str(llm.get("intent") or "").strip()
                if llm_intent in _INTENT_LABELS:
                    intent = llm_intent
                intent_source = "llm"
            except Exception as exc:
                llm_error = f"{type(exc).__name__}: {exc}"
        result = {
            "status": "completed",
            "query": query,
            "intent": intent,
            "intent_source": intent_source,
            "terms": terms,
            "urls": urls,
            "platforms": platforms,
            "risk_scenarios": risk_scenarios,
            "suggested_tools": _suggest_intent_tools(urls, platforms, terms),
            "requires_collection": bool(terms or urls),
        }
        if llm_error:
            result["llm_error"] = llm_error
        return result

    def inspect_evidence_state(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        terms = [str(item).strip() for item in args.get("terms") or [] if str(item).strip()] or extract_terms(query)
        freshness_hours = int(args.get("freshness_hours") or 24)
        samples = self.store.samples(1000)
        leads = self.store.leads(500)
        entities = self.store.entities(2000)
        result = search_items(query, terms, samples, leads, entities, 20)
        source_runs = self.store.source_runs(100)
        raw_items = self.store.raw_items(300)
        unprocessed_raw = self.store.unanalyzed_raw_items(300)
        latest_sample_at = _latest_at(result["samples"], ["created_at", "published_at"])
        latest_lead_at = _latest_at(result["leads"], ["updated_at", "created_at"])
        latest_entity_at = _latest_at(result["entities"], ["created_at"])
        latest_source_run_at = _latest_at(source_runs, ["created_at"])
        latest_raw_at = _latest_at(raw_items, ["created_at", "published_at"])
        latest_relevant_at = _max_iso([latest_sample_at, latest_lead_at, latest_entity_at])
        evidence_count = len(result["samples"]) + len(result["leads"]) + len(result["entities"])
        freshness = _freshness(latest_relevant_at, freshness_hours)
        stale = evidence_count == 0 or bool(freshness.get("stale", True))
        suggested_tools = []
        if unprocessed_raw:
            suggested_tools.append("process_pipeline")
        if evidence_count == 0 or stale:
            suggested_tools.extend(_collection_suggestions(query, terms))
        if evidence_count > 0:
            suggested_tools.extend(["aggregate_leads", "judge_risk_with_llm", "write_risk_report"])
        return {
            "status": "completed",
            "query": query,
            "terms": terms,
            "freshness_hours": freshness_hours,
            "sample_count": len(result["samples"]),
            "lead_count": len(result["leads"]),
            "entity_count": len(result["entities"]),
            "evidence_count": evidence_count,
            "unprocessed_raw_count": len(unprocessed_raw),
            "latest_sample_at": latest_sample_at,
            "latest_lead_at": latest_lead_at,
            "latest_entity_at": latest_entity_at,
            "latest_raw_at": latest_raw_at,
            "latest_source_run_at": latest_source_run_at,
            "latest_relevant_at": latest_relevant_at,
            "freshness": freshness,
            "stale": stale,
            "should_collect": evidence_count == 0 or stale,
            "suggested_tools": _dedupe_strings(suggested_tools),
            "top_samples": [_compact_sample(item) for item in result["samples"][:5]],
            "top_leads": [_compact_lead(item) for item in result["leads"][:5]],
            "top_entities": [_compact_entity(item) for item in result["entities"][:8]],
        }

    def search_memory(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        terms = [str(item).strip() for item in args.get("terms") or [] if str(item).strip()] or extract_terms(query)
        limit = int(args.get("limit") or 12)
        all_entities = self.store.entities(2000)
        result = search_items(query, terms, self.store.samples(500), self.store.leads(300), all_entities, limit)
        entities = _merge_bound_entities(result["entities"], result["leads"], result["samples"], all_entities)
        return {
            "query": query,
            "terms": terms,
            "sample_count": len(result["samples"]),
            "lead_count": len(result["leads"]),
            "entity_count": len(entities),
            "samples": [_compact_sample(item) for item in result["samples"]],
            "leads": [_compact_lead(item) for item in result["leads"]],
            "entities": [_compact_entity(item) for item in entities],
        }

    def collect_rss(self, args: dict[str, Any]) -> dict[str, Any]:
        feeds = [str(url).strip() for url in args.get("feeds") or args.get("urls") or [] if str(url).strip()]
        return self.collect(CollectRequest(source_type="rss", name=str(args.get("name") or "论坛 RSS/Atom"), target=feeds[0] if feeds else "", options={"feeds": feeds}))

    def collect_manual_upload(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.collect(
            CollectRequest(
                source_type="manual_upload",
                name=str(args.get("name") or "手动上传"),
                target=str(args.get("target") or ""),
                items=args.get("items") or [],
                options={
                    "content": args.get("content", ""),
                    "text": args.get("text", ""),
                    "links": args.get("links") or args.get("urls") or [],
                    "images": args.get("images") or [],
                },
            )
        )

    def collect_goofish(self, args: dict[str, Any]) -> dict[str, Any]:
        options = {key: value for key, value in args.items() if key not in {"items", "name", "target"}}
        return self.collect(
            CollectRequest(
                source_type="goofish",
                name=str(args.get("name") or "闲鱼采集"),
                target=str(args.get("target") or args.get("keyword") or ""),
                items=args.get("items") or [],
                options=options,
            )
        )

    def collect_xhs(self, args: dict[str, Any]) -> dict[str, Any]:
        options = {key: value for key, value in args.items() if key not in {"items", "name", "target"}}
        return self.collect(
            CollectRequest(
                source_type="xhs",
                name=str(args.get("name") or "小红书采集"),
                target=str(args.get("target") or args.get("keyword") or ""),
                items=args.get("items") or [],
                options=options,
            )
        )

    def collect_configured_sources(self, _: dict[str, Any]) -> dict[str, Any]:
        configs = [config for config in load_source_configs(self.config_path) if config.enabled]
        results = []
        total = 0
        for config in configs:
            result = self.collect(CollectRequest(source_type=config.source_type, name=config.name, target=config.target, options=config.options))
            results.append(result)
            total += int(result.get("raw_saved", 0) or 0)
        return {"status": "completed", "configured_sources": len(configs), "raw_saved": total, "results": results}

    def process_pipeline(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit") or 200)
        raw_items = self.store.unanalyzed_raw_items(limit)
        analysis = analyze_raw_batch(raw_items)
        saved = self.store.save_samples(analysis["samples"], analysis["entities"])
        artifacts_saved = self.store.save_sample_artifacts(analysis.get("artifacts", []))
        # 无论产出样本与否（重复、过短同样算处理过），都要标记，避免反复进入未处理队列
        self.store.mark_raw_items_processed([str(item.get("id") or "") for item in raw_items])
        return {
            "status": "completed",
            "raw_processed": len(raw_items),
            "samples_saved": saved["samples"],
            "entities_saved": saved["entities"],
            "artifacts_saved": artifacts_saved,
            "rejected_count": len(analysis["rejected"]),
            "rejected": analysis["rejected"][:10],
        }

    def extract_entities_with_llm(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        terms = [str(item).strip() for item in args.get("terms") or [] if str(item).strip()] or extract_terms(query)
        limit = int(args.get("limit") or 12)
        mode = str(args.get("mode") or "auto").lower()
        if mode not in {"auto", "llm", "rules"}:
            mode = "auto"
        samples = self.store.samples(500)
        if query or terms:
            ranked = search_items(query, terms, samples, self.store.leads(300), self.store.entities(1000), limit)
            target_samples = ranked["samples"] or samples[:limit]
        else:
            target_samples = samples[:limit]

        all_entities: list[Entity] = []
        llm_errors: list[str] = []
        llm_used = False
        for sample in target_samples[:limit]:
            rows = extract_structured_entities(sample)
            if mode != "rules" and llm_enabled():
                try:
                    llm_rows = self._extract_sample_entities_by_llm(sample)
                    rows.extend(llm_rows)
                    llm_used = True
                except Exception as exc:
                    llm_errors.append(f"{sample.get('id')}: {type(exc).__name__}: {exc}")
            elif mode == "llm" and not llm_enabled():
                llm_errors.append("未配置 LLM/vLLM，无法执行 llm 模式")
            all_entities.extend(_dedupe_entity_objects(rows))
        saved = self.store.save_samples([], all_entities)
        return {
            "status": "completed",
            "query": query,
            "terms": terms,
            "mode": mode,
            "llm_used": llm_used,
            "sample_count": len(target_samples[:limit]),
            "entities_extracted": len(all_entities),
            "entities_saved": saved["entities"],
            "llm_errors": llm_errors[:8],
            "entities": [_compact_entity(item.to_dict()) for item in all_entities[:24]],
        }

    def aggregate_leads(self, _: dict[str, Any]) -> dict[str, Any]:
        leads = build_leads(self.store.samples(1000), self.store.entities(2000))
        self.store.replace_leads(leads)
        return {"status": "completed", "lead_count": len(leads), "leads": [_compact_lead(lead.to_dict()) for lead in leads[:10]]}

    def judge_risk_with_llm(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        terms = [str(item).strip() for item in args.get("terms") or [] if str(item).strip()] or extract_terms(query)
        evidence = self.search_memory({"query": query, "terms": terms, "limit": 8})
        if not llm_enabled():
            return {"status": "skipped", "reason": "未配置 LLM/vLLM", "risk_level": _risk_level_from_evidence(evidence), "evidence": evidence}
        result = call_chat_json(RISK_JUDGE_PROMPT, {"query": query, "evidence": evidence})
        return {"status": "completed", **result, "evidence": evidence}

    def write_risk_report(self, args: dict[str, Any]) -> dict[str, Any]:
        objective = str(args.get("objective") or "情报研判").strip()
        query = str(args.get("query") or objective).strip()
        terms = [str(item).strip() for item in args.get("terms") or [] if str(item).strip()] or extract_terms(query)
        evidence = self.search_memory({"query": query, "terms": terms, "limit": 12})
        risk_level = _risk_level_from_evidence(evidence)
        llm_assessment: dict[str, Any] = {}
        if llm_enabled() and evidence["sample_count"] + evidence["lead_count"] + evidence["entity_count"] > 0:
            try:
                llm_assessment = call_chat_json(RISK_JUDGE_PROMPT, {"query": query, "evidence": evidence})
                risk_level = str(llm_assessment.get("risk_level") or risk_level)
            except Exception as exc:
                llm_assessment = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}

        evidence_items = _evidence_items(evidence)
        citations = _citations(evidence_items)
        if evidence["sample_count"] + evidence["lead_count"] + evidence["entity_count"] == 0:
            if not terms:
                executive_summary = f"未能从「{query}」中提取出可用的检索词（品牌、产品、账号、链接等），无法定位相关证据。请在问题里给出明确目标，或在右侧配置页填写企业/品牌。"
                actions = ["在提问中用引号标出目标关键词，例如 “TRAE”。", "在配置页填写企业/品牌和重点关键词后重新提问。", "上传链接、截图或文本线索，作为初始证据。"]
            else:
                executive_summary = f"围绕「{query}」未发现可确认的风险线索。Agent 已检索当前情报库，并在可用时尝试采集配置源；当前证据不足，不能编造结论。"
                actions = ["补充手动上传、小红书、闲鱼或论坛 RSS/Atom 数据后重新运行 Agent。", "为目标添加别名、域名、账号、链接等扩展检索词。", "若目标是品牌或企业，补充品牌名、域名、App 名、账号体系和重点平台。"]
        else:
            risk_labels = _top_risks(evidence["samples"], evidence["leads"])
            executive_summary = f"围绕「{query}」发现 {evidence['sample_count']} 条相关样本、{evidence['lead_count']} 条线索、{evidence['entity_count']} 个实体。风险等级：{risk_level}。"
            if risk_labels:
                executive_summary += f" 主要风险类型：{'、'.join(risk_labels)}。"
            actions = _recommended_actions(risk_level, evidence)

        assessment = str(llm_assessment.get("assessment") or "")
        if assessment:
            executive_summary = f"{executive_summary}\n\n模型研判：{assessment}"

        risk_events = _risk_events(evidence)
        lead_evidence_chains = _lead_evidence_chains(risk_events, evidence_items, evidence)
        answer = _formatted_answer(query, risk_level, executive_summary, evidence, evidence_items, actions, citations)
        report = {
            "status": "completed",
            "objective": objective,
            "query": query,
            "terms": terms,
            "risk_level": risk_level,
            "answer": answer,
            "executive_summary": executive_summary,
            "conclusion": _plain_conclusion(executive_summary),
            "risk_categories": _risk_categories(evidence),
            "risk_events": risk_events,
            "lead_evidence_chains": lead_evidence_chains,
            "trend_signals": _trend_signals(evidence),
            "lead_entities": _lead_entities(risk_events, evidence),
            "source_coverage": _source_coverage(evidence),
            "evidence_items": evidence_items,
            "citations": citations,
            "evidence": evidence,
            "recommended_actions": actions,
            "follow_up_questions": _follow_up_questions(query, evidence),
            "llm_assessment": llm_assessment,
        }
        return report

    def persist_findings(self, args: dict[str, Any]) -> dict[str, Any]:
        objective = str(args.get("objective") or "情报研判").strip()
        query = str(args.get("query") or objective).strip()
        report = args.get("report") if isinstance(args.get("report"), dict) else {}
        if not report:
            report = self.write_risk_report({"objective": objective, "query": query})
        evidence = {
            "sample_ids": [item.get("sample_id") or item.get("id") for item in report.get("evidence_items", []) if item.get("sample_id") or item.get("id")],
            "risk_events": report.get("risk_events", [])[:8],
            "lead_entities": report.get("lead_entities", [])[:8],
            "source_coverage": report.get("source_coverage", [])[:8],
            "citations": report.get("citations", [])[:12],
        }
        run_id = str(args.get("run_id") or "")
        finding = {
            "id": f"finding_{stable_hash(run_id)[:16]}" if run_id else new_id("finding"),
            "run_id": run_id,
            "objective": objective,
            "query": query,
            "risk_level": str(report.get("risk_level") or "none"),
            "summary": str(report.get("executive_summary") or report.get("answer") or "")[:1200],
            "report": report,
            "evidence": evidence,
            "created_at": utc_now(),
        }
        self.store.save_agent_finding(finding)
        return {
            "status": "completed",
            "finding_id": finding["id"],
            "risk_level": finding["risk_level"],
            "summary": finding["summary"],
            "evidence": evidence,
        }

    def collect(self, request: CollectRequest) -> dict[str, Any]:
        result = self.connectors.collect(request)
        saved = self.store.save_raw_items(result.items)
        run = {
            "id": new_id("source_run"),
            "source_type": result.source_type,
            "source_name": result.source_name,
            "target": result.target,
            "status": result.status,
            "raw_count": len(result.items),
            "error": result.error,
            "created_at": utc_now(),
        }
        self.store.save_source_run(run)
        return {
            "status": result.status,
            "source_type": result.source_type,
            "source_name": result.source_name,
            "target": result.target,
            "raw_collected": len(result.items),
            "raw_saved": saved,
            "error": result.error,
            "run": run,
            "items": [_compact_raw(item.to_dict()) for item in result.items[:8]],
        }

    def _extract_sample_entities_by_llm(self, sample: dict[str, Any]) -> list[Entity]:
        payload = {
            "sample": {
                "id": sample.get("id"),
                "source_type": sample.get("source_type"),
                "source_name": sample.get("source_name"),
                "url": sample.get("url"),
                "author": sample.get("author"),
                "published_at": sample.get("published_at"),
                "risk_types": sample.get("risk_types", []),
                "risk_tags": sample.get("risk_tags", []),
                "text": str(sample.get("text") or "")[:1600],
            }
        }
        result = call_chat_json(ENTITY_EXTRACTION_PROMPT, payload)
        rows = result.get("entities") if isinstance(result.get("entities"), list) else []
        entities: list[Entity] = []
        sample_id = str(sample.get("id") or "")
        for row in rows[:16]:
            if not isinstance(row, dict):
                continue
            entity_type = _normalize_entity_type(str(row.get("entity_type") or ""))
            value = str(row.get("value") or "").strip()
            if not entity_type or not value:
                continue
            normalized = str(row.get("normalized_value") or normalize_entity(entity_type, value)).strip()
            confidence = _safe_confidence(row.get("confidence"), 0.78)
            context = str(row.get("context") or "")[:180]
            entities.append(Entity(sample_id=sample_id, entity_type=entity_type, value=value, normalized_value=normalized, confidence=confidence, context=context))
        return entities


def _compact_raw(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item.get(key) for key in ["id", "source_type", "source_name", "url", "author", "published_at"]} | {"content": str(item.get("content") or "")[:240]}


def _compact_sample(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item.get(key) for key in ["id", "source_type", "source_name", "severity", "confidence", "summary", "url", "author", "published_at", "created_at", "screenshot_url", "screenshot_path"]} | {
        "text": str(item.get("text") or "")[:280],
        "risk_types": item.get("risk_types", []),
        "risk_tags": item.get("risk_tags", []),
        "evidence": item.get("evidence", [])[:6],
        "artifacts": item.get("artifacts", [])[:4],
    }


def _compact_entity(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item.get(key) for key in ["id", "sample_id", "entity_type", "value", "normalized_value", "confidence"]}


def _compact_lead(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item.get(key) for key in ["id", "title", "summary", "severity", "score", "status"]} | {
        "risk_types": item.get("risk_types", []),
        "risk_tags": item.get("risk_tags", []),
        "sample_ids": item.get("sample_ids", [])[:12],
        "entity_ids": item.get("entity_ids", [])[:24],
        "sample_count": len(item.get("sample_ids", [])),
        "entity_count": len(item.get("entity_ids", [])),
    }


def _merge_bound_entities(
    matched_entities: list[dict[str, Any]],
    leads: list[dict[str, Any]],
    samples: list[dict[str, Any]],
    all_entities: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    entity_ids = {str(entity.get("id") or "") for entity in matched_entities if entity.get("id")}
    sample_ids = {str(sample.get("id") or "") for sample in samples if sample.get("id")}
    for lead in leads:
        entity_ids.update(str(item) for item in lead.get("entity_ids", []) if item)
        sample_ids.update(str(item) for item in lead.get("sample_ids", []) if item)

    rows = []
    for entity in all_entities:
        entity_id = str(entity.get("id") or "")
        sample_id = str(entity.get("sample_id") or "")
        if (entity_id and entity_id in entity_ids) or (sample_id and sample_id in sample_ids):
            rows.append(entity)
    return _dedupe_entity_dicts(matched_entities + rows)


def _dedupe_entity_dicts(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    rows = []
    for entity in entities:
        key = str(entity.get("id") or "")
        if not key:
            key = "|".join([str(entity.get("sample_id") or ""), str(entity.get("entity_type") or ""), str(entity.get("normalized_value") or entity.get("value") or "")])
        if key in seen:
            continue
        seen.add(key)
        rows.append(entity)
    return rows


def _dedupe_entity_objects(entities: list[Entity]) -> list[Entity]:
    seen: set[tuple[str, str, str]] = set()
    rows: list[Entity] = []
    for entity in entities:
        key = (entity.sample_id, entity.entity_type, entity.normalized_value)
        if key in seen:
            continue
        seen.add(key)
        rows.append(entity)
    return rows


def _normalize_entity_type(value: str) -> str:
    allowed = {
        "url",
        "domain",
        "im_account",
        "seller_account",
        "item_id",
        "price",
        "location",
        "tool_asset",
        "account_asset",
        "data_asset",
        "payment_signal",
        "slang",
        "risk_feature",
        "wechat",
        "telegram",
        "qq",
        "phone",
        "email",
        "tool",
        "payment",
    }
    aliases = {
        "seller": "seller_account",
        "author": "seller_account",
        "account": "account_asset",
        "tool": "tool_asset",
        "payment": "payment_signal",
        "contact": "im_account",
    }
    normalized = aliases.get(value.strip().lower(), value.strip().lower())
    return normalized if normalized in allowed else ""


def _safe_confidence(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return max(0.0, min(1.0, number))


def _risk_level_from_evidence(evidence: dict[str, Any]) -> str:
    severities = [item.get("severity", "low") for item in evidence.get("samples", []) + evidence.get("leads", [])]
    return max_severity(*severities) if severities else "none"


def _intent_label(query: str) -> str:
    text = query or ""
    if any(word in text for word in ["有没有", "是否", "线索", "查", "查询", "发现"]):
        return "evidence_discovery"
    if any(word in text for word in ["趋势", "最近", "近", "变化", "本周", "30 天", "30天"]):
        return "trend_analysis"
    if any(word in text for word in ["处置", "建议", "怎么办", "优先"]):
        return "response_advice"
    return "risk_intelligence_analysis"


def _platform_hints(query: str) -> list[str]:
    text = query or ""
    lowered = text.lower()
    platforms = []
    if "小红书" in text or "xiaohongshu" in lowered or "xhs" in lowered:
        platforms.append("xhs")
    if "闲鱼" in text or "goofish" in lowered or "xianyu" in lowered:
        platforms.append("goofish")
    if "rss" in lowered or "论坛" in text or "社区" in text:
        platforms.append("rss")
    if "链接" in text or "截图" in text or extract_urls(text):
        platforms.append("manual_upload")
    return platforms


def _scenario_hints(query: str) -> list[str]:
    hits = []
    lowered = (query or "").lower()
    for scenario, words in SCENARIO_RULES.items():
        if any(word.lower() in lowered or word in query for word in words):
            hits.append(scenario)
    return hits or ["unknown"]


def _suggest_intent_tools(urls: list[str], platforms: list[str], terms: list[str]) -> list[str]:
    suggested = []
    if urls:
        suggested.append("collect_manual_upload")
    if "xhs" in platforms:
        suggested.append("collect_xhs")
    if "goofish" in platforms:
        suggested.append("collect_goofish")
    if "rss" in platforms:
        suggested.append("collect_rss")
    if not suggested:
        suggested.append("inspect_evidence_state")
    if terms and not platforms:
        suggested.extend(["collect_configured_sources", "collect_xhs", "collect_goofish"])
    return _dedupe_strings(suggested)


def _collection_suggestions(query: str, terms: list[str]) -> list[str]:
    platforms = _platform_hints(query)
    suggestions = []
    if "manual_upload" in platforms:
        suggestions.append("collect_manual_upload")
    if "xhs" in platforms:
        suggestions.append("collect_xhs")
    if "goofish" in platforms:
        suggestions.append("collect_goofish")
    if "rss" in platforms:
        suggestions.append("collect_rss")
    suggestions.append("collect_configured_sources")
    if terms and "xhs" not in platforms:
        suggestions.append("collect_xhs")
    if terms and "goofish" not in platforms:
        suggestions.append("collect_goofish")
    return suggestions


def _latest_at(rows: list[dict[str, Any]], fields: list[str]) -> str:
    candidates = []
    for row in rows:
        for field in fields:
            value = str(row.get(field) or "").strip()
            if value:
                candidates.append(value)
    return _max_iso(candidates)


def _max_iso(values: list[str]) -> str:
    parsed = [(_parse_dt(value), value) for value in values if value]
    parsed = [(dt, value) for dt, value in parsed if dt is not None]
    if not parsed:
        return ""
    parsed.sort(key=lambda item: item[0], reverse=True)
    return parsed[0][0].isoformat()


def _parse_dt(value: str) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _freshness(latest_at: str, freshness_hours: int) -> dict[str, Any]:
    dt = _parse_dt(latest_at)
    if not dt:
        return {"latest_at": "", "age_hours": None, "freshness_hours": freshness_hours, "stale": True}
    age_hours = max(0.0, (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() / 3600)
    return {
        "latest_at": dt.isoformat(),
        "age_hours": round(age_hours, 2),
        "freshness_hours": freshness_hours,
        "stale": age_hours > freshness_hours,
    }


def _dedupe_strings(items: list[str]) -> list[str]:
    seen = set()
    rows = []
    for item in items:
        value = str(item or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        rows.append(value)
    return rows


def _top_risks(samples: list[dict[str, Any]], leads: list[dict[str, Any]]) -> list[str]:
    counts: dict[str, int] = {}
    for item in samples + leads:
        for risk in item.get("risk_types", []):
            if risk == "benign":
                continue
            counts[str(risk)] = counts.get(str(risk), 0) + 1
    return [risk_label(risk) for risk, _ in sorted(counts.items(), key=lambda pair: pair[1], reverse=True)[:5]]


def _risk_events(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    events = []
    for lead in evidence.get("leads", [])[:6]:
        entities = _entities_for_binding(lead.get("entity_ids", []), lead.get("sample_ids", []), evidence)
        events.append(
            {
                "id": lead.get("id") or "",
                "title": lead.get("title") or "风险线索",
                "summary": lead.get("summary") or "",
                "risk_level": lead.get("severity") or "low",
                "risk_types": [str(item) for item in lead.get("risk_types", [])],
                "risk_type_labels": [risk_label(str(item)) for item in lead.get("risk_types", [])],
                "risk_tags": lead.get("risk_tags", []),
                "sample_count": lead.get("sample_count", 0),
                "entity_count": len(entities),
                "sample_ids": lead.get("sample_ids", [])[:12],
                "entity_ids": [item.get("id") for item in entities if item.get("id")][:24],
                "entities": entities,
            }
        )
    existing_titles = {item["title"] for item in events}
    for sample in evidence.get("samples", [])[:8]:
        title = sample.get("summary") or sample.get("source_name") or "风险样本"
        if title in existing_titles:
            continue
        sample_id = sample.get("id")
        entities = _entities_for_binding([], [sample_id] if sample_id else [], evidence)
        events.append(
            {
                "id": sample.get("id") or "",
                "title": title,
                "summary": sample.get("text") or sample.get("summary") or "",
                "risk_level": sample.get("severity") or "low",
                "risk_types": [str(item) for item in sample.get("risk_types", []) if item != "benign"],
                "risk_type_labels": [risk_label(str(item)) for item in sample.get("risk_types", []) if item != "benign"],
                "risk_tags": sample.get("risk_tags", []),
                "sample_count": 1,
                "entity_count": len(entities),
                "sample_ids": [sample_id] if sample_id else [],
                "entity_ids": [item.get("id") for item in entities if item.get("id")][:24],
                "entities": entities,
                "url": sample.get("url") or "",
            }
        )
        if len(events) >= 8:
            break
    return events


def _entities_for_binding(entity_ids: list[Any], sample_ids: list[Any], evidence: dict[str, Any], limit: int = 10) -> list[dict[str, Any]]:
    ids = {str(item) for item in entity_ids if item}
    samples = {str(item) for item in sample_ids if item}
    rows = []
    for entity in evidence.get("entities", []):
        entity_id = str(entity.get("id") or "")
        sample_id = str(entity.get("sample_id") or "")
        if (entity_id and entity_id in ids) or (sample_id and sample_id in samples):
            rows.append(_bound_entity(entity))
    return _dedupe_bound_entities(rows)[:limit]


def _bound_entity(entity: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": entity.get("id") or "",
        "sample_id": entity.get("sample_id") or "",
        "entity_type": entity.get("entity_type") or "",
        "value": entity.get("value") or "",
        "normalized_value": entity.get("normalized_value") or entity.get("value") or "",
        "confidence": entity.get("confidence", 0),
        "context": entity.get("context") or "",
    }


def _dedupe_bound_entities(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    priority = {
        "seller_account": 0,
        "im_account": 1,
        "wechat": 2,
        "telegram": 3,
        "url": 4,
        "domain": 5,
        "item_id": 6,
        "price": 7,
        "account_asset": 8,
        "tool_asset": 9,
        "data_asset": 10,
        "payment_signal": 11,
        "risk_feature": 12,
        "location": 13,
    }
    seen: set[tuple[str, str, str]] = set()
    rows = []
    for entity in entities:
        entity_type = str(entity.get("entity_type") or "")
        value = str(entity.get("normalized_value") or entity.get("value") or "")
        sample_id = str(entity.get("sample_id") or "")
        if not entity_type or not value:
            continue
        key = (sample_id, entity_type, value)
        if key in seen:
            continue
        seen.add(key)
        rows.append(entity)
    rows.sort(key=lambda item: (priority.get(str(item.get("entity_type") or ""), 99), -float(item.get("confidence") or 0)))
    return rows


def _trend_signals(evidence: dict[str, Any]) -> list[str]:
    samples = evidence.get("samples", [])
    leads = evidence.get("leads", [])
    entities = evidence.get("entities", [])
    signals = []
    if not samples and not leads and not entities:
        return ["当前检索范围内未形成可确认趋势，建议扩大关键词和数据源后复核。"]

    sources: dict[str, int] = {}
    for sample in samples:
        source = str(sample.get("source_name") or sample.get("source_type") or "未知来源")
        sources[source] = sources.get(source, 0) + 1
    if sources:
        top_sources = "、".join(f"{source}({count})" for source, count in sorted(sources.items(), key=lambda pair: pair[1], reverse=True)[:4])
        signals.append(f"相关样本主要来自 {top_sources}。")

    risk_types: dict[str, int] = {}
    for item in samples + leads:
        for risk in item.get("risk_types", []):
            if risk == "benign":
                continue
            risk_types[str(risk)] = risk_types.get(str(risk), 0) + 1
    if risk_types:
        top_risks = "、".join(f"{risk_label(risk)}({count})" for risk, count in sorted(risk_types.items(), key=lambda pair: pair[1], reverse=True)[:5])
        signals.append(f"风险形态集中在 {top_risks}。")

    entity_types: dict[str, int] = {}
    for entity in entities:
        entity_type = str(entity.get("entity_type") or "")
        if entity_type:
            entity_types[entity_type] = entity_types.get(entity_type, 0) + 1
    if entity_types:
        top_entities = "、".join(f"{entity_type}({count})" for entity_type, count in sorted(entity_types.items(), key=lambda pair: pair[1], reverse=True)[:5])
        signals.append(f"可处置实体以 {top_entities} 为主。")
    return signals[:5]


def _lead_entities(risk_events: list[dict[str, Any]], evidence: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for event in risk_events:
        entities = event.get("entities")
        if not isinstance(entities, list):
            entities = _entities_for_binding(event.get("entity_ids", []), event.get("sample_ids", []), evidence)
        rows.append(
            {
                "lead_id": event.get("id") or "",
                "lead_title": event.get("title") or "风险线索",
                "sample_ids": event.get("sample_ids", [])[:12],
                "entities": entities[:10],
            }
        )
    return rows


def _lead_evidence_chains(risk_events: list[dict[str, Any]], evidence_items: list[dict[str, Any]], evidence: dict[str, Any]) -> list[dict[str, Any]]:
    evidence_by_sample = {str(item.get("sample_id") or item.get("id") or ""): item for item in evidence_items}
    sample_by_id = {str(item.get("id") or ""): item for item in evidence.get("samples", [])}
    chains = []
    for event in risk_events:
        sample_ids = [str(item) for item in event.get("sample_ids", []) if item]
        samples = []
        for sample_id in sample_ids:
            evidence_item = evidence_by_sample.get(sample_id)
            sample = sample_by_id.get(sample_id)
            if evidence_item:
                samples.append(evidence_item)
            elif sample:
                samples.append(_chain_sample(sample))
        entities = event.get("entities")
        if not isinstance(entities, list):
            entities = _entities_for_binding(event.get("entity_ids", []), sample_ids, evidence)
        chains.append(
            {
                "lead_id": event.get("id") or "",
                "title": event.get("title") or "风险线索",
                "summary": event.get("summary") or "",
                "risk_level": event.get("risk_level") or "low",
                "risk_types": event.get("risk_types", []),
                "risk_type_labels": event.get("risk_type_labels", []),
                "risk_tags": event.get("risk_tags", []),
                "sample_count": len(samples) or int(event.get("sample_count") or 0),
                "entity_count": len(entities),
                "samples": samples[:8],
                "entities": entities[:12],
            }
        )
    return chains


def _chain_sample(sample: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": sample.get("id") or "",
        "sample_id": sample.get("id") or "",
        "source_type": sample.get("source_type") or "unknown",
        "source_name": sample.get("source_name") or sample.get("source_type") or "未知来源",
        "platform": _platform_label(str(sample.get("source_type") or "unknown")),
        "severity": sample.get("severity") or "low",
        "summary": sample.get("summary") or sample.get("text") or "",
        "text": sample.get("text") or "",
        "url": sample.get("url") or "",
        "author": sample.get("author") or "",
        "published_at": sample.get("published_at") or sample.get("created_at") or "",
        "risk_types": [str(item) for item in sample.get("risk_types", []) if item != "benign"],
        "risk_type_labels": [risk_label(str(item)) for item in sample.get("risk_types", []) if item != "benign"],
        "risk_tags": sample.get("risk_tags", []),
        "artifacts": sample.get("artifacts", [])[:4],
        "screenshot_url": sample.get("screenshot_url") or "",
        "screenshot_path": sample.get("screenshot_path") or "",
    }


def _source_coverage(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for sample in evidence.get("samples", []):
        source_type = str(sample.get("source_type") or "unknown")
        source_name = str(sample.get("source_name") or source_type)
        key = f"{source_type}:{source_name}"
        row = rows.setdefault(key, {"source_type": source_type, "source_name": source_name, "sample_count": 0, "high_risk_count": 0})
        row["sample_count"] += 1
        if sample.get("severity") in {"high", "critical"}:
            row["high_risk_count"] += 1
    return sorted(rows.values(), key=lambda row: (row["high_risk_count"], row["sample_count"]), reverse=True)


def _evidence_items(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for index, sample in enumerate(evidence.get("samples", [])[:12], start=1):
        source_type = str(sample.get("source_type") or "unknown")
        source_name = str(sample.get("source_name") or source_type)
        url = str(sample.get("url") or "")
        rows.append(
            {
                "ref": f"E{index}",
                "id": sample.get("id"),
                "sample_id": sample.get("id"),
                "source": sample.get("source_name") or sample.get("source_type"),
                "source_type": source_type,
                "source_name": source_name,
                "platform": _platform_label(source_type),
                "severity": sample.get("severity"),
                "summary": sample.get("summary") or sample.get("text"),
                "text": sample.get("text") or "",
                "url": url,
                "link": url,
                "author": sample.get("author") or "",
                "published_at": sample.get("published_at") or sample.get("created_at") or "",
                "created_at": sample.get("created_at") or "",
                "risk_types": [str(item) for item in sample.get("risk_types", []) if item != "benign"],
                "risk_type_labels": [risk_label(str(item)) for item in sample.get("risk_types", []) if item != "benign"],
                "risk_tags": sample.get("risk_tags", []),
                "confidence": sample.get("confidence", 0),
                "artifacts": sample.get("artifacts", [])[:4],
                "screenshot_url": sample.get("screenshot_url") or "",
                "screenshot_path": sample.get("screenshot_path") or "",
            }
        )
    return rows


def _citations(evidence_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for item in evidence_items:
        rows.append(
            {
                "ref": item.get("ref"),
                "sample_id": item.get("sample_id"),
                "source_type": item.get("source_type"),
                "source_name": item.get("source_name"),
                "platform": item.get("platform"),
                "url": item.get("url") or "",
                "published_at": item.get("published_at") or "",
                "summary": item.get("summary") or "",
            }
        )
    return rows


def _risk_categories(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    categories: dict[str, dict[str, Any]] = {}
    for sample in evidence.get("samples", []):
        risk_types = [str(item) for item in sample.get("risk_types", []) if item != "benign"] or ["benign"]
        for risk_type in risk_types:
            row = categories.setdefault(
                risk_type,
                {
                    "risk_type": risk_type,
                    "label": risk_label(risk_type),
                    "sample_count": 0,
                    "lead_count": 0,
                    "max_severity": "none",
                    "sources": {},
                },
            )
            row["sample_count"] += 1
            row["max_severity"] = max_severity(row["max_severity"], str(sample.get("severity") or "none"))
            source = str(sample.get("source_name") or sample.get("source_type") or "未知来源")
            row["sources"][source] = row["sources"].get(source, 0) + 1
    for lead in evidence.get("leads", []):
        for risk_type in [str(item) for item in lead.get("risk_types", []) if item != "benign"] or ["benign"]:
            row = categories.setdefault(
                risk_type,
                {
                    "risk_type": risk_type,
                    "label": risk_label(risk_type),
                    "sample_count": 0,
                    "lead_count": 0,
                    "max_severity": "none",
                    "sources": {},
                },
            )
            row["lead_count"] += 1
            row["max_severity"] = max_severity(row["max_severity"], str(lead.get("severity") or "none"))
    result = []
    for row in categories.values():
        sources = row.pop("sources")
        row["sources"] = [{"name": name, "count": count} for name, count in sorted(sources.items(), key=lambda pair: pair[1], reverse=True)]
        result.append(row)
    return sorted(result, key=lambda item: (item["sample_count"] + item["lead_count"], severity_rank(item["max_severity"])), reverse=True)


def _formatted_answer(
    query: str,
    risk_level: str,
    executive_summary: str,
    evidence: dict[str, Any],
    evidence_items: list[dict[str, Any]],
    actions: list[str],
    citations: list[dict[str, Any]],
) -> str:
    refs = " ".join(f"[{item['ref']}]" for item in citations[:5] if item.get("ref"))
    summary = _plain_conclusion(executive_summary)
    evidence_lines = []
    for item in evidence_items[:5]:
        source = item.get("source_name") or item.get("source_type") or "未知来源"
        title = truncate_text(str(item.get("summary") or ""), 90)
        url = item.get("url") or "无链接"
        evidence_lines.append(f"- [{item.get('ref')}] {source}：{title}；链接：{url}")
    if not evidence_lines:
        evidence_lines.append("- 当前没有可引用证据。")
    action_lines = [f"- {item}" for item in actions[:4]] or ["- 暂无建议动作。"]
    return "\n".join(
        [
            "## 结论",
            f"围绕「{query}」的风险等级为：{risk_level}。{summary}" + (f" {refs}" if refs else ""),
            "",
            "## 证据",
            *evidence_lines,
            "",
            "## 判断依据",
            f"- 相关样本：{evidence.get('sample_count', 0)} 条；风险线索：{evidence.get('lead_count', 0)} 条；实体：{evidence.get('entity_count', 0)} 个。",
            f"- 主要风险类型：{'、'.join(_top_risks(evidence.get('samples', []), evidence.get('leads', []))) or '暂无'}。",
            "",
            "## 建议动作",
            *action_lines,
        ]
    )


def _plain_conclusion(text: str) -> str:
    first = str(text or "").split("\n", 1)[0]
    return first.strip()


def _platform_label(source_type: str) -> str:
    return {"goofish": "闲鱼", "xhs": "小红书", "rss": "RSS/Atom", "manual_upload": "手动上传"}.get(source_type, source_type or "未知")


def truncate_text(text: str, max_len: int) -> str:
    return text if len(text) <= max_len else text[:max_len] + "..."


def _recommended_actions(risk_level: str, evidence: dict[str, Any]) -> list[str]:
    actions = ["优先复核高危样本中的链接、账号和联系方式。", "将重复实体加入观察或处置清单。", "继续周期性采集配置源，观察同源扩散。"]
    entity_types = {str(item.get("entity_type") or "") for item in evidence.get("entities", [])}
    risk_types = {str(risk) for item in evidence.get("samples", []) + evidence.get("leads", []) for risk in item.get("risk_types", [])}
    if risk_level in {"high", "critical"}:
        actions.insert(0, "立即对高危样本做人工复核，确认是否需要封禁、下架、报备或联动平台处置。")
    if entity_types & {"url", "domain", "telegram", "wechat", "phone", "qq"}:
        actions.append("对链接、域名、IM 账号和联系方式做黑名单、关联扩线和历史复现。")
    if risk_types & {"account_trade", "data_trade"}:
        actions.append("核查是否涉及企业账号、用户数据或实名资产外流，并拉起内部账号安全排查。")
    if risk_types & {"tool_trade", "cheating"}:
        actions.append("提取工具名、脚本名和交易话术，补充到作弊特征库与巡检关键词。")
    return actions[:7]


def _follow_up_questions(query: str, evidence: dict[str, Any]) -> list[str]:
    if evidence.get("sample_count", 0) + evidence.get("lead_count", 0) == 0:
        return [
            f"是否要把「{query}」扩展为品牌别名、域名、App 名和账号关键词后重跑？",
            "是否需要先采集小红书、闲鱼或论坛 RSS 的实时结果？",
            "是否有截图、聊天记录或链接可以手动上传作为初始证据？",
        ]
    return [
        "这些线索里哪些需要优先处置？",
        "能否按来源平台拆分风险分布？",
        "帮我继续追问这些账号、链接和工具是否存在关联团伙。",
    ]
