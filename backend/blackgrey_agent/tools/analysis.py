from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any
from urllib.parse import parse_qs, urlparse

from blackgrey_agent.models import Entity, IntelSample, RiskLead, RawItem, normalize_text, stable_hash, utc_now


RISK_RULES = {
    "fraud": {
        "label": "诈骗",
        "keywords": ["返利", "垫付", "杀猪盘", "带单", "投资群", "高收益", "刷流水", "资金盘", "高返", "稳赚", "内幕"],
        "tags": ["资金诱导", "虚假收益"],
    },
    "traffic_diversion": {
        "label": "引流",
        "keywords": ["加v", "加V", "微信", "私聊", "进群", "跳转", "备用链接", "客服", "tg", "telegram", "vx", "私我"],
        "tags": ["联系方式引流", "跨平台跳转"],
    },
    "cheating": {
        "label": "作弊",
        "keywords": ["刷单", "补量", "接任务", "众包", "跑量", "养号", "拉新", "代做", "返佣", "带单", "控评", "点赞", "任务单", "做单", "刷量"],
        "tags": ["任务众包", "平台作弊"],
    },
    "tool_trade": {
        "label": "工具交易",
        "keywords": ["脚本", "软件", "外挂", "工具", "协议", "自动化", "群控", "源码", "协议号", "工具包", "破解"],
        "tags": ["工具售卖", "自动化资产"],
    },
    "account_trade": {
        "label": "账号买卖",
        "keywords": ["账号", "实名号", "老号", "白号", "批发", "出售", "收号", "号商", "成品号", "矩阵号"],
        "tags": ["账号资产", "批量交易"],
    },
    "data_trade": {
        "label": "数据交易",
        "keywords": ["料子", "数据", "库", "名单", "手机号", "身份证", "精准粉", "通讯录", "数据包"],
        "tags": ["数据资产", "隐私风险"],
    },
    "code_farm": {
        "label": "接码养号",
        "keywords": ["接码", "猫池", "验证码", "卡商", "实卡", "虚拟号", "短信通道", "验证码通道", "接码平台"],
        "tags": ["接码养号", "验证码资源"],
    },
    "recruiting": {
        "label": "招募代理",
        "keywords": ["招代理", "招人", "日结", "招募", "收徒", "带队", "招商", "招学员", "代理加盟", "招兼职", "日结高佣"],
        "tags": ["人员招募", "代理发展"],
    },
}

HIGH_RISK_TERMS = ["垫付", "实名", "身份证", "银行卡", "跑分", "洗钱", "资金盘", "外挂", "群控", "料子", "接码", "猫池", "协议号", "U商"]

# 反诈 / 安全教育内容信号。命中即视为正向科普，不触发情报告警。
SAFETY_SIGNALS = ["反诈", "防诈", "风险提示", "风险提醒", "谨防", "警惕", "不要相信", "切勿", "官方提醒", "安全提示", "提醒用户", "防范", "谨慎甄别", "请勿轻信"]

SEVERITY_ORDER = {"none": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
SEVERITY_BY_RANK = {0: "none", 1: "low", 2: "medium", 3: "high", 4: "critical"}

RISK_LABELS = {risk_type: spec["label"] for risk_type, spec in RISK_RULES.items()} | {"benign": "低风险"}


def risk_label(risk_type: str) -> str:
    return RISK_LABELS.get(risk_type, risk_type)


def severity_rank(value: str) -> int:
    return SEVERITY_ORDER.get(value, 0)


def max_severity(*values: str) -> str:
    return max(values, key=severity_rank) if values else "none"


def clean_raw_items(raw_items: list[dict[str, Any]]) -> dict[str, Any]:
    seen: set[str] = set()
    accepted = []
    rejected = []
    for item in raw_items:
        text = normalize_text(str(item.get("content") or item.get("text") or ""))
        fingerprint = stable_hash(text)[:24]
        if len(text) < 6:
            rejected.append({"raw_id": item.get("id"), "reason": "too_short", "text": text})
            continue
        if fingerprint in seen:
            rejected.append({"raw_id": item.get("id"), "reason": "duplicate_in_batch", "text": text[:120]})
            continue
        seen.add(fingerprint)
        accepted.append({**item, "content": text, "fingerprint": fingerprint})
    return {"accepted": accepted, "rejected": rejected}


def is_safety_notice(text: str) -> bool:
    """识别反诈 / 安全教育类内容：这类文本会提及风险词，但属于正向科普，不应触发情报告警。"""
    return any(signal in text for signal in SAFETY_SIGNALS)


def classify_intent(text: str) -> dict[str, Any]:
    if is_safety_notice(text):
        return {
            "risk_types": ["benign"],
            "risk_tags": [],
            "severity": "low",
            "confidence": 0.3,
            "summary": text[:100],
            "evidence": [],
            "benign_safe": True,
        }
    matched_types = []
    tags = []
    evidence = []
    lowered = text.lower()
    for risk_type, spec in RISK_RULES.items():
        hits = [kw for kw in spec["keywords"] if kw.lower() in lowered or kw in text]
        if hits:
            matched_types.append(risk_type)
            tags.extend(spec["tags"])
            evidence.extend(hits[:4])
    if not matched_types:
        return {
            "risk_types": ["benign"],
            "risk_tags": [],
            "severity": "low",
            "confidence": 0.35,
            "summary": text[:100],
            "evidence": [],
            "benign_safe": False,
        }
    severity = "medium"
    confidence = min(0.96, 0.55 + 0.08 * len(set(evidence)) + 0.08 * len(matched_types))
    if any(term in text for term in HIGH_RISK_TERMS) or len(matched_types) >= 3:
        severity = "high"
    if any(term in text for term in ["跑分", "洗钱", "身份证", "银行卡", "料子"]):
        severity = "critical"
    return {
        "risk_types": _dedupe(matched_types),
        "risk_tags": _dedupe(tags),
        "severity": severity,
        "confidence": round(confidence, 2),
        "summary": summarize_text(text, matched_types),
        "evidence": _dedupe(evidence),
        "benign_safe": False,
    }


def extract_entities(text: str, sample_id: str) -> list[Entity]:
    patterns = {
        "url": r"https?://[^\s，。；;）)]+",
        "email": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
        "telegram": r"(?<![A-Za-z0-9._%+-])@[A-Za-z0-9_]{4,}|t\.me/[A-Za-z0-9_./-]+",
        "wechat": r"(?:微信|VX|vx|加V|加v|V)[:：\s]*([A-Za-z][A-Za-z0-9_-]{5,20})",
        "phone": r"(?<!\d)(?:1[3-9]\d{9})(?!\d)",
        "qq": r"(?:QQ|qq)[:：\s]*([1-9]\d{5,11})",
        "payment": r"垫付|日结|周结|日返|返佣|佣金|收款码|付款码|U商|U币|usdt|代收|代付|跑分|银行卡|转账|打款|结算|收款",
        "tool": r"群控|脚本|外挂|协议号|自动化工具|接码平台|跑分平台|发卡平台|猫池",
    }
    entities: list[Entity] = []
    urls: list[str] = []
    for entity_type, pattern in patterns.items():
        for match in re.finditer(pattern, text):
            value = match.group(1) if match.groups() else match.group(0)
            normalized = normalize_entity(entity_type, value)
            context = text[max(0, match.start() - 40) : match.end() + 40]
            entities.append(Entity(sample_id=sample_id, entity_type=entity_type, value=value, normalized_value=normalized, context=context))
            if entity_type == "url":
                urls.append(value)
    for host in _domains_from_urls(urls):
        entities.append(Entity(sample_id=sample_id, entity_type="domain", value=host, normalized_value=host.lower(), confidence=0.75, context=""))
    for term in extract_slang(text):
        entities.append(Entity(sample_id=sample_id, entity_type="slang", value=term, normalized_value=term, confidence=0.7, context=text[:160]))
    return _dedupe_entities(entities)


def extract_structured_entities(sample: dict[str, Any]) -> list[Entity]:
    sample_id = str(sample.get("id") or "")
    if not sample_id:
        return []
    text = str(sample.get("text") or sample.get("content") or "")
    url = str(sample.get("url") or "").strip()
    author = str(sample.get("author") or "").strip()
    source_type = str(sample.get("source_type") or "").strip()
    source_name = str(sample.get("source_name") or "").strip()
    entities = extract_entities(text, sample_id)
    metadata = sample.get("metadata") if isinstance(sample.get("metadata"), dict) else {}

    if url:
        entities.append(_entity(sample_id, "url", url, url.rstrip("/"), 0.9, "来源链接"))
        host = urlparse(url).netloc.strip().lower()
        if host:
            entities.append(_entity(sample_id, "domain", host, host, 0.82, "来源链接域名"))
        for key in ["id", "itemId", "item_id", "note_id", "xsec_token"]:
            value = _query_value(url, key)
            if value:
                entities.append(_entity(sample_id, "item_id", value, value, 0.86, "来源链接参数"))

    if author:
        entities.append(_entity(sample_id, "seller_account", author, author.lower(), 0.86, source_name or source_type or "发布者"))

    for label, pattern, entity_type in [
        ("price", r"(?:价格|报价|佣金|结算|标价)[:：\s]*([¥￥]?\s?\d+(?:\.\d+)?(?:\s?元|\s?U|\s?USDT)?)", "price"),
        ("location", r"(?:地区|区域|市场)[:：\s]*([\u4e00-\u9fffA-Za-z0-9_-]{2,20})", "location"),
        ("seller", r"(?:卖家|作者|发布者)[:：\s]*([^\s，。；;|]{2,40})", "seller_account"),
    ]:
        for match in re.finditer(pattern, text):
            value = match.group(1).strip()
            entities.append(_entity(sample_id, entity_type, value, normalize_entity(entity_type, value), 0.78, text[max(0, match.start() - 30) : match.end() + 30]))

    for key, entity_type in [
        ("item_id", "item_id"),
        ("itemId", "item_id"),
        ("note_id", "item_id"),
        ("price", "price"),
        ("area", "location"),
        ("keyword", "risk_feature"),
        ("platform", "risk_feature"),
    ]:
        value = metadata.get(key)
        if value:
            text_value = str(value)
            entities.append(_entity(sample_id, entity_type, text_value, normalize_entity(entity_type, text_value), 0.74, f"metadata.{key}"))

    for term in _asset_terms(text, sample.get("risk_types") or []):
        entities.append(_entity(sample_id, term["entity_type"], term["value"], term["normalized_value"], term["confidence"], term["context"]))
    return _dedupe_entities(entities)


def analyze_raw_batch(raw_items: list[dict[str, Any]]) -> dict[str, Any]:
    cleaned = clean_raw_items(raw_items)
    samples: list[IntelSample] = []
    entities: list[Entity] = []
    artifacts: list[dict[str, Any]] = []
    for item in cleaned["accepted"]:
        raw = RawItem(
            id=str(item.get("id") or ""),
            source_type=str(item.get("source_type") or ""),
            source_name=str(item.get("source_name") or ""),
            content=str(item.get("content") or ""),
            url=str(item.get("url") or ""),
            author=str(item.get("author") or ""),
            published_at=str(item.get("published_at") or ""),
            metadata=item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
            created_at=str(item.get("created_at") or ""),
        )
        analysis = classify_intent(raw.content)
        sample = IntelSample(
            raw_id=raw.id,
            source_type=raw.source_type,
            source_name=raw.source_name,
            text=raw.content,
            fingerprint=str(item["fingerprint"]),
            risk_types=analysis["risk_types"],
            risk_tags=analysis["risk_tags"],
            severity=analysis["severity"],
            confidence=analysis["confidence"],
            summary=analysis["summary"],
            evidence=analysis["evidence"],
            url=raw.url,
            author=raw.author,
            published_at=raw.published_at,
        )
        sample_entities = [] if analysis.get("benign_safe") else extract_entities(raw.content, sample.id)
        sample.severity = _escalate_severity(sample.severity, sample_entities)
        samples.append(sample)
        entities.extend(sample_entities)
        if sample.risk_types != ["benign"]:
            artifacts.extend(_sample_artifacts_from_raw(raw, sample.id))
    return {"samples": samples, "entities": entities, "artifacts": artifacts, "rejected": cleaned["rejected"]}


def _sample_artifacts_from_raw(raw: RawItem, sample_id: str) -> list[dict[str, Any]]:
    metadata = raw.metadata if isinstance(raw.metadata, dict) else {}
    rows = []
    screenshot_path = str(metadata.get("screenshot_path") or "").strip()
    screenshot_url = str(metadata.get("screenshot_url") or "").strip()
    image_ref = str(metadata.get("image_ref") or "").strip()
    if screenshot_path:
        rows.append(_artifact(sample_id, raw, "screenshot", screenshot_path, screenshot_url, "采集截图", metadata))
    elif image_ref:
        rows.append(_artifact(sample_id, raw, "image", image_ref, image_ref if image_ref.startswith(("http://", "https://", "/")) else "", "图片线索", metadata))
    return rows


def _artifact(sample_id: str, raw: RawItem, artifact_type: str, path: str, url: str, title: str, metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "art_" + stable_hash(sample_id, artifact_type, path)[:16],
        "sample_id": sample_id,
        "raw_id": raw.id,
        "artifact_type": artifact_type,
        "path": path,
        "url": url,
        "source_url": raw.url,
        "title": title,
        "metadata": {key: value for key, value in metadata.items() if key not in {"screenshot_path", "screenshot_url"}},
        "created_at": utc_now(),
    }


def build_leads(samples: list[dict[str, Any]], entities: list[dict[str, Any]]) -> list[RiskLead]:
    entity_by_sample: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entity in entities:
        entity_by_sample[str(entity.get("sample_id"))].append(entity)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sample in samples:
        risk_types = [risk for risk in sample.get("risk_types", []) if risk != "benign"]
        if not risk_types:
            continue
        anchor = _lead_anchor(sample, entity_by_sample.get(sample["id"], []))
        key = "|".join(sorted(risk_types)) + "|" + anchor
        grouped[key].append(sample)
    leads = []
    for key, rows in grouped.items():
        risk_counter = Counter(risk for row in rows for risk in row.get("risk_types", []) if risk != "benign")
        tag_counter = Counter(tag for row in rows for tag in row.get("risk_tags", []))
        severity = max_severity(*[row.get("severity", "low") for row in rows])
        entity_ids = []
        for row in rows:
            entity_ids.extend(entity.get("id") for entity in entity_by_sample.get(row["id"], []) if entity.get("id"))
        risk_types = [risk for risk, _ in risk_counter.most_common()]
        title = f"{risk_label(risk_types[0])}线索 / {len(rows)} 条样本"
        score = _lead_score(rows, severity)
        leads.append(
            RiskLead(
                title=title,
                summary=_lead_summary(rows, risk_types, tag_counter),
                risk_types=risk_types,
                risk_tags=[tag for tag, _ in tag_counter.most_common(8)],
                severity=severity,
                score=score,
                sample_ids=[row["id"] for row in rows],
                entity_ids=_dedupe([str(item) for item in entity_ids if item]),
            )
        )
    leads.sort(key=lambda lead: lead.score, reverse=True)
    return leads


def search_items(query: str, terms: list[str], samples: list[dict[str, Any]], leads: list[dict[str, Any]], entities: list[dict[str, Any]], limit: int = 20) -> dict[str, Any]:
    if not terms:
        terms = extract_terms(query)
    return {
        "query": query,
        "terms": terms,
        "samples": _rank(samples, terms, ["text", "summary", "source_name", "url", "risk_types", "risk_tags"], limit),
        "leads": _rank(leads, terms, ["title", "summary", "risk_types", "risk_tags"], limit),
        "entities": _rank(entities, terms, ["entity_type", "value", "normalized_value", "context"], limit),
    }


# 提取检索词时整体丢弃的 token
STOP_TERMS = {"有没有", "关于", "相关", "线索", "情报", "风险", "帮我", "查询", "分析", "哪些", "什么", "最近", "我们", "公司", "企业", "外部", "内部", "是否", "存在", "平台"}

# 中文连写串里作为分隔符的功能词/口语词，长词优先参与切分
_STOP_SPLITS = [
    "有没有", "是不是", "查一下", "看一下", "我们公司", "请问",
    "帮我", "帮忙", "麻烦", "查询", "查查", "看看", "分析", "关于", "相关",
    "线索", "情报", "风险", "哪些", "什么", "怎么", "如何", "最近", "近期",
    "我们", "你们", "他们", "公司", "企业", "品牌", "平台", "外部", "内部",
    "是否", "存在", "出现", "涉及", "还有", "以及", "或者", "这个", "那个",
    "本周", "今天", "昨天", "现在", "一下",
    "的", "了", "吗", "呢", "吧", "啊", "嘛", "么", "是", "有", "在", "上", "里", "和", "与", "对", "要", "去", "能", "会", "被", "把",
]
_STOP_SPLIT_RE = re.compile("|".join(sorted(_STOP_SPLITS, key=len, reverse=True)))


def extract_terms(text: str) -> list[str]:
    quoted = re.findall(r"[\"'“”‘’](.*?)[\"'“”‘’]", text or "")
    if quoted:
        return _dedupe([item.strip() for item in quoted if item.strip()])
    tokens: list[str] = []
    for run in re.findall(r"[A-Za-z0-9_.:-]{2,}|[\u4e00-\u9fff]{2,}", text or ""):
        if re.fullmatch(r"[\u4e00-\u9fff]+", run):
            # 中文没有空格分词，用功能词把整句切成候选词，避免整句被当成一个 token
            tokens.extend(piece for piece in _STOP_SPLIT_RE.split(run) if len(piece) >= 2)
        else:
            tokens.append(run)
    filtered = [token for token in tokens if token not in STOP_TERMS and not (token.isdigit() and len(token) < 5)]
    return _dedupe(filtered)[:8]


def extract_urls(text: str) -> list[str]:
    return re.findall(r"https?://[^\s，。；;）)]+", text or "")


def normalize_entity(entity_type: str, value: str) -> str:
    value = value.strip()
    if entity_type in {"url", "telegram"}:
        return value.rstrip("/")
    if entity_type in {"domain", "email", "wechat", "qq", "phone", "seller_account"}:
        return value.lower()
    return value


def extract_slang(text: str) -> list[str]:
    candidates = ["料子", "白号", "老号", "群控", "跑分", "接码", "养号", "垫付", "车队", "水军", "协议号"]
    return [term for term in candidates if term in text]


def summarize_text(text: str, risk_types: list[str]) -> str:
    prefix = "、".join(risk_label(risk) for risk in risk_types[:3])
    return f"疑似{prefix}内容：{text[:90]}"


def _lead_anchor(sample: dict[str, Any], entities: list[dict[str, Any]]) -> str:
    for entity_type in ["url", "telegram", "wechat", "phone", "qq", "tool"]:
        for entity in entities:
            if entity.get("entity_type") == entity_type:
                return f"{entity_type}:{entity.get('normalized_value')}"
    return str(sample.get("source_name") or "unknown")


def _lead_score(rows: list[dict[str, Any]], severity: str) -> float:
    base = {"low": 10, "medium": 35, "high": 70, "critical": 90}.get(severity, 20)
    confidence = sum(float(row.get("confidence") or 0) for row in rows) / max(len(rows), 1)
    return round(base + min(20, len(rows) * 3) + confidence * 10, 2)


def _lead_summary(rows: list[dict[str, Any]], risk_types: list[str], tag_counter: Counter[str]) -> str:
    labels = "、".join(risk_label(risk) for risk in risk_types)
    tags = "、".join(tag for tag, _ in tag_counter.most_common(4))
    first = rows[0].get("summary") or rows[0].get("text", "")[:80]
    return f"聚合到 {len(rows)} 条样本，风险类型为 {labels}；主要标签：{tags or '待复核'}。代表样本：{first}"


def _rank(items: list[dict[str, Any]], terms: list[str], fields: list[str], limit: int) -> list[dict[str, Any]]:
    # 没有检索词就没有相关性依据：返回空，让上游明确报告"无法提取检索词"，
    # 而不是把库里最近的数据当作"相关证据"返回
    if not terms:
        return []
    scored = []
    for item in items:
        haystack = " ".join(str(item.get(field) or "") for field in fields).lower()
        score = 0
        for term in terms:
            needle = term.lower()
            if needle and needle in haystack:
                score += 10 + len(needle)
        if score:
            scored.append((score, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:limit]]


def _domains_from_urls(urls: list[str]) -> list[str]:
    hosts = []
    for url in urls:
        host = urlparse(url).netloc.strip().lower()
        if host:
            hosts.append(host)
    return _dedupe(hosts)


def _query_value(url: str, key: str) -> str:
    parsed = urlparse(url)
    values = parse_qs(parsed.query).get(key) or []
    return str(values[0]).strip() if values else ""


def _entity(sample_id: str, entity_type: str, value: str, normalized_value: str, confidence: float, context: str) -> Entity:
    return Entity(sample_id=sample_id, entity_type=entity_type, value=str(value), normalized_value=str(normalized_value), confidence=confidence, context=str(context)[:180])


def _asset_terms(text: str, risk_types: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    patterns = [
        ("account_asset", r"([A-Za-z0-9\u4e00-\u9fff._-]{1,24}(?:账号|实名号|老号|白号|成品号|额度号|独享号))"),
        ("tool_asset", r"([A-Za-z0-9\u4e00-\u9fff._-]{1,24}(?:脚本|工具|软件|外挂|群控|协议号|接码平台|猫池))"),
        ("data_asset", r"([A-Za-z0-9\u4e00-\u9fff._-]{1,24}(?:料子|数据包|名单|通讯录|手机号|身份证))"),
        ("payment_signal", r"(垫付|返佣|收款码|付款码|代收|代付|跑分|USDT|U商|日结|周结|结算)"),
    ]
    for entity_type, pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            value = match.group(1).strip()
            rows.append(
                {
                    "entity_type": entity_type,
                    "value": value,
                    "normalized_value": normalize_entity(entity_type, value),
                    "confidence": 0.72,
                    "context": text[max(0, match.start() - 36) : match.end() + 36],
                }
            )
    if "account_trade" in risk_types and "账号" in text:
        rows.append({"entity_type": "risk_feature", "value": "账号交易话术", "normalized_value": "账号交易话术", "confidence": 0.62, "context": text[:140]})
    return rows


def _escalate_severity(severity: str, entities: list[Entity]) -> str:
    """实体证据反哺风险分级：资金线索 / 工具售卖叠加私下联系方式时，提升为高危。"""
    rank = SEVERITY_ORDER.get(severity, 1)
    types = {entity.entity_type for entity in entities}
    contact_types = {"wechat", "telegram", "qq", "phone", "email"}
    if types & {"payment", "tool"} and types & contact_types:
        rank = max(rank, 3)
    return SEVERITY_BY_RANK.get(rank, severity)


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result = []
    for value in values:
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _dedupe_entities(entities: list[Entity]) -> list[Entity]:
    seen: set[tuple[str, str]] = set()
    result = []
    for entity in entities:
        key = (entity.entity_type, entity.normalized_value)
        if key in seen:
            continue
        seen.add(key)
        result.append(entity)
    return result
