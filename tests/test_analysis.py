from __future__ import annotations

import unittest

from blackgrey_agent.tools.analysis import (
    analyze_raw_batch,
    classify_intent,
    extract_entities,
    extract_structured_entities,
    extract_terms,
    is_safety_notice,
    search_items,
)


def _entity_types(text: str) -> set[str]:
    return {entity.entity_type for entity in extract_entities(text, "sample")}


def _raw(content: str, raw_id: str = "r1") -> list[dict[str, str]]:
    return [{"id": raw_id, "content": content, "source_type": "manual_upload", "source_name": "test"}]


class ClassifyIntentTest(unittest.TestCase):
    def test_detects_code_farm_and_recruiting(self) -> None:
        result = classify_intent("接码平台稳定，猫池验证码通道，日结招代理")
        self.assertIn("code_farm", result["risk_types"])
        self.assertIn("recruiting", result["risk_types"])
        self.assertFalse(result["benign_safe"])

    def test_detects_cheating_from_rebate_and_lead(self) -> None:
        result = classify_intent("老师带单高返利，垫付后返佣")
        self.assertIn("fraud", result["risk_types"])
        self.assertIn("cheating", result["risk_types"])

    def test_safety_notice_is_benign(self) -> None:
        text = "平台发布反诈风险提示，提醒用户不要相信返利垫付和私聊链接。"
        self.assertTrue(is_safety_notice(text))
        result = classify_intent(text)
        self.assertEqual(result["risk_types"], ["benign"])
        self.assertTrue(result["benign_safe"])

    def test_high_risk_terms_escalate_to_critical(self) -> None:
        result = classify_intent("出售实名料子和身份证数据包")
        self.assertEqual(result["severity"], "critical")


class ExtractEntitiesTest(unittest.TestCase):
    def test_extracts_email(self) -> None:
        self.assertIn("email", _entity_types("号商邮箱 lead-data@example.com"))

    def test_email_not_misread_as_telegram(self) -> None:
        types = _entity_types("号商邮箱 lead-data@example.com")
        self.assertIn("email", types)
        self.assertNotIn("telegram", types)

    def test_extracts_telegram_handle(self) -> None:
        self.assertIn("telegram", _entity_types("联系 @gray_toolkit"))

    def test_extracts_domain_from_url(self) -> None:
        entities = extract_entities("备用链接 https://t.me/rebate_lab", "s")
        domains = {entity.normalized_value for entity in entities if entity.entity_type == "domain"}
        self.assertIn("t.me", domains)

    def test_extracts_payment_signals(self) -> None:
        self.assertIn("payment", _entity_types("垫付后返佣，日结高佣"))

    def test_wechat_handles_colon_and_space_separator(self) -> None:
        entities = extract_entities("加V: rebate8888", "s")
        wechats = {entity.normalized_value for entity in entities if entity.entity_type == "wechat"}
        self.assertIn("rebate8888", wechats)


class ExtractTermsTest(unittest.TestCase):
    def test_quoted_keyword_wins(self) -> None:
        self.assertEqual(extract_terms("有没有关于 “TRAE” 的相关线索？"), ["TRAE"])

    def test_chinese_sentence_extracts_brand(self) -> None:
        self.assertIn("字节跳动", extract_terms("帮我查一下字节跳动的外部风险"))

    def test_function_words_are_not_terms(self) -> None:
        terms = extract_terms("我们公司最近30天有哪些外部风险")
        self.assertNotIn("我们公司最近", terms)
        self.assertNotIn("30", terms)

    def test_platform_and_scenario_words_survive(self) -> None:
        terms = extract_terms("闲鱼上有没有卖我们品牌仿品的")
        self.assertIn("仿品", terms)


class SearchItemsTest(unittest.TestCase):
    def test_empty_terms_returns_no_evidence(self) -> None:
        samples = [{"id": "s1", "text": "出售实名老号", "summary": "", "source_name": "", "url": "", "risk_types": [], "risk_tags": []}]
        result = search_items("帮帮忙", [], samples, [], [])
        self.assertEqual(result["samples"], [])
        self.assertEqual(result["leads"], [])
        self.assertEqual(result["entities"], [])

    def test_terms_match_samples(self) -> None:
        samples = [{"id": "s1", "text": "TRAE 账号出售", "summary": "", "source_name": "", "url": "", "risk_types": [], "risk_tags": []}]
        result = search_items("查 TRAE", ["TRAE"], samples, [], [])
        self.assertEqual(len(result["samples"]), 1)


class SeverityEscalationTest(unittest.TestCase):
    def test_payment_plus_contact_escalates_to_high(self) -> None:
        # classify 仅命中 1 类风险 → medium；资金线索(收款码)叠加联系方式(vx) 应反哺升为 high
        result = analyze_raw_batch(_raw("收款码结算，微信 vx: payup8888"))
        self.assertEqual(result["samples"][0].severity, "high")

    def test_safety_notice_sample_has_no_entities(self) -> None:
        result = analyze_raw_batch(_raw("反诈提醒：不要相信垫付返利，谨防诈骗。", "r2"))
        self.assertEqual(result["entities"], [])

    def test_structured_entities_from_market_sample(self) -> None:
        sample = {
            "id": "sample_market",
            "source_type": "goofish",
            "source_name": "闲鱼采集",
            "text": "标题: TRAE 国际版账号3美刀额度，直接发账号密码，价格: ¥0.90 地区: 陕西 卖家: seller_x",
            "url": "https://www.goofish.com/item?id=1055149584112",
            "author": "seller_x",
            "risk_types": ["account_trade"],
            "metadata": {"item_id": "1055149584112", "price": "¥0.90", "area": "陕西"},
        }
        entities = extract_structured_entities(sample)
        pairs = {(entity.entity_type, entity.normalized_value) for entity in entities}
        self.assertIn(("seller_account", "seller_x"), pairs)
        self.assertIn(("item_id", "1055149584112"), pairs)
        self.assertIn(("price", "¥0.90"), pairs)
        self.assertIn(("location", "陕西"), pairs)
        self.assertIn(("account_asset", "国际版账号"), pairs)


if __name__ == "__main__":
    unittest.main()
