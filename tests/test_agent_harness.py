from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from blackgrey_agent.agent import AgentHarness, AgentToolbox
from blackgrey_agent.connectors import ConnectorRegistry
from blackgrey_agent.storage import SQLiteStore


class AgentHarnessTest(unittest.TestCase):
    def test_agent_runs_tool_loop_and_reports_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "agent.db"
            config = Path(tmp) / "sources.json"
            config.write_text(
                '{"sources":[{"id":"s1","source_type":"manual_upload","name":"case","enabled":true,"options":{"content":"TRAE 刷单返佣任务，垫付后返佣，加V: trae8888，链接 https://t.me/trae_case"}}]}',
                encoding="utf-8",
            )
            store = SQLiteStore(db)
            result = AgentHarness(store, config, max_steps=9).run("有没有关于 “TRAE” 的相关线索？")
            tools = [step["tool_name"] for step in result["steps"] if step.get("tool_name")]
            self.assertEqual(result["status"], "completed")
            self.assertIn("inspect_runtime", tools)
            self.assertIn("search_memory", tools)
            self.assertIn("collect_configured_sources", tools)
            self.assertIn("process_pipeline", tools)
            self.assertIn("write_risk_report", tools)
            self.assertIn("TRAE", result["answer"])
            self.assertGreater(store.dashboard()["stats"]["sample_count"], 0)

    def test_delete_agent_run_removes_history_report_and_finding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            payload = {
                "run_id": "agent_delete_case",
                "objective": "删除测试",
                "status": "completed",
                "planner": "test",
                "answer": "done",
                "report": {"risk_level": "low"},
                "steps": [],
                "started_at": "2026-06-08T00:00:00+00:00",
                "finished_at": "2026-06-08T00:00:01+00:00",
            }
            store.save_agent_run(payload)
            store.save_agent_finding(
                {
                    "id": "finding_delete_case",
                    "run_id": "agent_delete_case",
                    "objective": "删除测试",
                    "query": "删除测试",
                    "risk_level": "low",
                    "summary": "done",
                    "report": {},
                    "evidence": {},
                }
            )
            deleted = store.delete_agent_run("agent_delete_case")
            self.assertEqual(deleted["agent_runs"], 1)
            self.assertEqual(deleted["agent_findings"], 1)
            self.assertEqual(store.agent_runs(), [])
            self.assertEqual(store.agent_findings(), [])

    def test_same_conversation_updates_one_history_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            first = {
                "run_id": "agent_same_thread",
                "objective": "有没有关于 seedance 的相关线索？",
                "status": "completed",
                "planner": "test",
                "answer": "first answer",
                "report": {"risk_level": "low"},
                "steps": [{"index": 1}],
                "started_at": "2026-06-08T00:00:00+00:00",
                "finished_at": "2026-06-08T00:00:01+00:00",
            }
            second = {
                **first,
                "objective": "还有吗",
                "answer": "second answer",
                "report": {"risk_level": "high"},
                "steps": [{"index": 1}, {"index": 2}],
                "finished_at": "2026-06-08T00:00:02+00:00",
            }
            store.save_agent_run(first)
            store.save_agent_run(second)
            runs = store.agent_runs()
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["run_id"], "agent_same_thread")
            self.assertEqual(runs[0]["objective"], "有没有关于 seedance 的相关线索？")
            self.assertEqual(runs[0]["answer"], "second answer")
            self.assertEqual(runs[0]["report"]["risk_level"], "high")
            self.assertEqual(len(runs[0]["steps"]), 2)

    def test_same_conversation_keeps_one_finding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            first = toolbox.persist_findings(
                {
                    "run_id": "agent_same_thread",
                    "objective": "首问",
                    "query": "首问",
                    "report": {"risk_level": "low", "answer": "first"},
                }
            )
            second = toolbox.persist_findings(
                {
                    "run_id": "agent_same_thread",
                    "objective": "追问",
                    "query": "追问",
                    "report": {"risk_level": "high", "answer": "second"},
                }
            )
            findings = store.agent_findings()
            self.assertEqual(first["finding_id"], second["finding_id"])
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0]["run_id"], "agent_same_thread")
            self.assertEqual(findings[0]["risk_level"], "high")

    def test_duplicate_raw_is_marked_processed_and_leaves_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            toolbox.collect_manual_upload({"text": "出售实名老号和群控脚本，加V: dupe8888", "name": "来源A"})
            toolbox.collect_manual_upload({"text": "出售实名老号和群控脚本，加V: dupe8888", "name": "来源B"})
            first = toolbox.process_pipeline({"limit": 20})
            second = toolbox.process_pipeline({"limit": 20})
            self.assertEqual(first["raw_processed"], 2)
            self.assertEqual(first["samples_saved"], 1)
            self.assertEqual(second["raw_processed"], 0)
            self.assertEqual(store.unanalyzed_raw_items(100), [])

    def test_report_top_risks_exclude_benign(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            toolbox.collect_manual_upload({"text": "TRAE 出售实名老号和群控脚本，加V: mix8888", "name": "风险"})
            toolbox.collect_manual_upload({"text": "TRAE 编辑器今天发布了新版本，体验不错", "name": "日常"})
            toolbox.process_pipeline({"limit": 20})
            toolbox.aggregate_leads({})
            report = toolbox.write_risk_report({"objective": "TRAE", "query": "TRAE", "terms": ["TRAE"]})
            self.assertNotIn("低风险", report["executive_summary"])

    def test_classify_user_intent_rules_mode_extracts_chinese_brand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            toolbox = AgentToolbox(SQLiteStore(Path(tmp) / "agent.db"), Path(tmp) / "missing.json")
            result = toolbox.classify_user_intent({"query": "帮我查一下字节跳动的外部风险"})
            self.assertEqual(result["intent_source"], "rules")
            self.assertIn("字节跳动", result["terms"])

    def test_report_without_terms_admits_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            toolbox.collect_manual_upload({"text": "出售实名老号和群控脚本，加V: zz8888", "name": "风险"})
            toolbox.process_pipeline({"limit": 20})
            report = toolbox.write_risk_report({"objective": "帮帮忙看看呢", "query": "帮帮忙看看呢"})
            self.assertEqual(report["terms"], [])
            self.assertEqual(report["evidence"]["sample_count"], 0)
            self.assertIn("检索词", report["executive_summary"])

    def test_toolbox_manual_upload_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            collect = toolbox.collect_manual_upload({"content": "出售实名老号和群控脚本，联系 @seller_tool"})
            pipeline = toolbox.process_pipeline({"limit": 20})
            leads = toolbox.aggregate_leads({})
            self.assertEqual(collect["raw_saved"], 1)
            self.assertEqual(pipeline["samples_saved"], 1)
            self.assertGreaterEqual(pipeline["entities_saved"], 1)
            self.assertGreaterEqual(leads["lead_count"], 1)

    def test_entity_extraction_tool_persists_market_entities(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            collect = toolbox.collect_goofish(
                {
                    "keyword": "TRAE",
                    "content": json.dumps(
                        {
                            "data": {
                                "resultList": [
                                    {
                                        "data": {
                                            "item": {
                                                "main": {
                                                    "exContent": {
                                                        "title": "TRAE 国际版账号3美刀额度",
                                                        "price": [{"text": "¥"}, {"text": "0.90"}],
                                                        "area": "陕西",
                                                        "userNickName": "seller_x",
                                                        "itemId": "1055149584112",
                                                    },
                                                    "targetUrl": "fleamarket://item?id=1055149584112",
                                                }
                                            }
                                        }
                                    }
                                ]
                            }
                        },
                        ensure_ascii=False,
                    ),
                }
            )
            pipeline = toolbox.process_pipeline({"limit": 20})
            extract = toolbox.extract_entities_with_llm({"query": "TRAE", "mode": "rules", "limit": 5})
            toolbox.aggregate_leads({})
            report = toolbox.write_risk_report({"objective": "TRAE 线索研判", "query": "TRAE", "terms": ["TRAE"]})
            self.assertEqual(collect["raw_saved"], 1)
            self.assertEqual(pipeline["samples_saved"], 1)
            self.assertGreaterEqual(extract["entities_saved"], 4)
            entity_types = {item["entity_type"] for item in store.entities(50)}
            self.assertIn("seller_account", entity_types)
            self.assertIn("item_id", entity_types)
            self.assertIn("price", entity_types)
            self.assertIn("account_asset", entity_types)
            self.assertNotIn("key_entities", report)
            self.assertGreaterEqual(report["risk_events"][0]["entity_count"], 1)
            self.assertGreaterEqual(len(report["risk_events"][0]["entities"]), 1)
            self.assertGreaterEqual(len(report["lead_entities"][0]["entities"]), 1)
            self.assertGreaterEqual(len(report["lead_evidence_chains"]), 1)
            self.assertGreaterEqual(len(report["lead_evidence_chains"][0]["samples"]), 1)
            self.assertGreaterEqual(len(report["lead_evidence_chains"][0]["entities"]), 1)

    def test_only_expected_source_connectors_are_exposed(self) -> None:
        specs = ConnectorRegistry().specs()
        source_types = {item["source_type"] for item in specs}
        self.assertEqual(source_types, {"manual_upload", "rss", "goofish", "xhs"})
        with tempfile.TemporaryDirectory() as tmp:
            toolbox = AgentToolbox(SQLiteStore(Path(tmp) / "agent.db"), Path(tmp) / "missing.json")
            tool_names = set(toolbox.registry.names())
            self.assertIn("collect_manual_upload", tool_names)
            self.assertIn("collect_rss", tool_names)
            self.assertIn("collect_goofish", tool_names)
            self.assertIn("collect_xhs", tool_names)
            self.assertNotIn("collect_web_page", tool_names)
            self.assertNotIn("collect_telegram_export", tool_names)

    def test_manual_upload_accepts_operator_text_link_and_image_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            collect = toolbox.collect_manual_upload(
                {
                    "text": "运营粘贴：TRAE 刷单返佣，垫付后返利，加V: manual8888",
                    "links": ["notaurl"],
                    "images": [{"path": "data/imports/case.png", "ocr_text": "图片文字：出售实名老号和群控脚本"}],
                }
            )
            pipeline = toolbox.process_pipeline({"limit": 20})
            self.assertEqual(collect["raw_saved"], 2)
            self.assertIn("跳过非 http(s) 链接", collect["error"])
            self.assertGreaterEqual(pipeline["samples_saved"], 2)

    def test_risk_sample_binds_image_artifact_to_report_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            collect = toolbox.collect_manual_upload(
                {
                    "images": [
                        {
                            "path": "/artifacts/screenshots/manual_case.png",
                            "ocr_text": "TRAE 刷单返佣任务，垫付后返利，加V: image8888",
                        }
                    ]
                }
            )
            pipeline = toolbox.process_pipeline({"limit": 20})
            toolbox.aggregate_leads({})
            report = toolbox.write_risk_report({"objective": "TRAE 图片线索", "query": "TRAE", "terms": ["TRAE"]})
            samples = store.samples(10)
            self.assertEqual(collect["raw_saved"], 1)
            self.assertEqual(pipeline["artifacts_saved"], 1)
            self.assertGreaterEqual(len(samples[0]["artifacts"]), 1)
            self.assertEqual(samples[0]["screenshot_url"], "/artifacts/screenshots/manual_case.png")
            self.assertEqual(report["evidence_items"][0]["screenshot_url"], "/artifacts/screenshots/manual_case.png")

    def test_goofish_export_payload_enters_pipeline(self) -> None:
        payload = {
            "data": {
                "resultList": [
                    {
                        "data": {
                            "item": {
                                "main": {
                                    "exContent": {
                                        "title": "TRAE 自动化脚本和实名老号批发",
                                        "price": [{"text": "¥"}, {"text": "188"}],
                                        "area": "上海",
                                        "userNickName": "tool_seller",
                                        "itemId": "gf_001",
                                    },
                                    "clickParam": {"args": {"publishTime": "1710000000000", "wantNum": 12, "tag": "freeship"}},
                                    "targetUrl": "fleamarket://item?id=gf_001",
                                }
                            }
                        }
                    }
                ]
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            collect = toolbox.collect_goofish({"keyword": "TRAE", "content": json.dumps(payload, ensure_ascii=False)})
            pipeline = toolbox.process_pipeline({"limit": 20})
            self.assertEqual(collect["raw_saved"], 1)
            self.assertEqual(collect["items"][0]["source_type"], "goofish")
            self.assertIn("https://www.goofish.com/item", collect["items"][0]["url"])
            self.assertGreaterEqual(pipeline["samples_saved"], 1)
            self.assertGreaterEqual(pipeline["entities_saved"], 1)

    def test_xhs_export_payload_enters_pipeline(self) -> None:
        payload = {
            "data": {
                "items": [
                    {
                        "id": "xhs_001",
                        "xsec_token": "token",
                        "note_card": {
                            "title": "TRAE 拉新接任务教程",
                            "desc": "刷单返佣，垫付后返利，加V xhs8888，进群看工具。",
                            "user": {"user_id": "u001", "nickname": "引流号"},
                            "interact_info": {"liked_count": "33", "comment_count": "8"},
                            "tag_list": [{"name": "副业"}],
                        },
                    }
                ]
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            collect = toolbox.collect_xhs({"keyword": "TRAE", "content": json.dumps(payload, ensure_ascii=False)})
            pipeline = toolbox.process_pipeline({"limit": 20})
            self.assertEqual(collect["raw_saved"], 1)
            self.assertEqual(collect["items"][0]["source_type"], "xhs")
            self.assertIn("https://www.xiaohongshu.com/explore/xhs_001", collect["items"][0]["url"])
            self.assertGreaterEqual(pipeline["samples_saved"], 1)
            self.assertGreaterEqual(pipeline["entities_saved"], 1)

    def test_keyword_search_requires_saved_browser_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteStore(Path(tmp) / "agent.db")
            toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
            goofish = toolbox.collect_goofish(
                {"keyword": "TRAE", "storage_state_path": str(Path(tmp) / "missing_goofish_state.json"), "cookie_path": str(Path(tmp) / "missing_goofish_cookie.txt")}
            )
            xhs = toolbox.collect_xhs(
                {"keyword": "TRAE", "storage_state_path": str(Path(tmp) / "missing_xhs_state.json"), "cookie_path": str(Path(tmp) / "missing_xhs_cookie.txt")}
            )
            self.assertEqual(goofish["status"], "failed")
            self.assertIn("保存合法登录态", goofish["error"])
            self.assertEqual(xhs["status"], "failed")
            self.assertIn("保存合法登录态", xhs["error"])

    def test_keyword_search_results_enter_pipeline_when_browser_returns_items(self) -> None:
        import blackgrey_agent.connectors.goofish as goofish
        import blackgrey_agent.connectors.xhs as xhs
        from blackgrey_agent.models import RawItem

        original_goofish = goofish._collect_browser_async
        original_xhs = xhs._collect_browser_async

        async def fake_goofish(request):
            return [
                RawItem(
                    source_type="goofish",
                    source_name="闲鱼",
                    content="标题: TRAE 群控脚本 价格: ¥188 卖家: seller",
                    url="https://www.goofish.com/item?id=1",
                    metadata={"keyword": "TRAE"},
                )
            ]

        async def fake_xhs(request):
            return [
                RawItem(
                    source_type="xhs",
                    source_name="小红书",
                    content="标题: TRAE 拉新接任务 正文: 刷单返佣 加V xhs8888",
                    url="https://www.xiaohongshu.com/explore/x1",
                    metadata={"keyword": "TRAE"},
                )
            ]

        goofish._collect_browser_async = fake_goofish
        xhs._collect_browser_async = fake_xhs
        try:
            with tempfile.TemporaryDirectory() as tmp:
                state_file = Path(tmp) / "state.json"
                state_file.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")
                store = SQLiteStore(Path(tmp) / "agent.db")
                toolbox = AgentToolbox(store, Path(tmp) / "missing.json")
                g = toolbox.collect_goofish({"keyword": "TRAE", "storage_state_path": str(state_file)})
                x = toolbox.collect_xhs({"keyword": "TRAE", "storage_state_path": str(state_file)})
                pipeline = toolbox.process_pipeline({"limit": 20})
                self.assertEqual(g["raw_saved"], 1)
                self.assertEqual(x["raw_saved"], 1)
                self.assertGreaterEqual(pipeline["samples_saved"], 2)
        finally:
            goofish._collect_browser_async = original_goofish
            xhs._collect_browser_async = original_xhs


if __name__ == "__main__":
    unittest.main()
