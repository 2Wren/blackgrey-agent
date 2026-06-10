from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from blackgrey_agent.connectors.base import CollectRequest, CollectResult
from blackgrey_agent.connectors.web import fetch_html
from blackgrey_agent.models import RawItem


class RSSConnector:
    source_type = "rss"
    display_name = "RSS/Atom"

    def collect(self, request: CollectRequest) -> CollectResult:
        feeds = request.options.get("feeds") or request.options.get("urls") or []
        if isinstance(feeds, str):
            feeds = [feeds]
        if request.target:
            feeds = [request.target, *[str(item) for item in feeds if str(item) != request.target]]
        items: list[RawItem] = []
        errors = []
        for feed_url in [str(item).strip() for item in feeds if str(item).strip()]:
            try:
                _, xml_text = fetch_html(feed_url)
                items.extend(_parse_feed(xml_text, request, feed_url))
            except Exception as exc:
                errors.append(f"{feed_url}: {type(exc).__name__}: {exc}")
        return CollectResult(request.source_type, request.name, request.target, items, error="; ".join(errors))


def _parse_feed(xml_text: str, request: CollectRequest, feed_url: str) -> list[RawItem]:
    root = ET.fromstring(xml_text)
    rows = []
    for item in root.findall(".//item"):
        title = _node_text(item, "title")
        link = _node_text(item, "link")
        desc = _strip(_node_text(item, "description"))
        pub = _node_text(item, "pubDate")
        rows.append(
            RawItem(
                source_type=request.source_type,
                source_name=request.name or feed_url,
                content=f"{title} {desc}".strip(),
                url=link,
                published_at=pub,
                metadata={"feed_url": feed_url},
            )
        )
    if rows:
        return rows
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for entry in root.findall(".//atom:entry", ns):
        title = _node_text(entry, "atom:title", ns)
        summary = _strip(_node_text(entry, "atom:summary", ns) or _node_text(entry, "atom:content", ns))
        link_node = entry.find("atom:link", ns)
        link = link_node.attrib.get("href", "") if link_node is not None else ""
        rows.append(
            RawItem(
                source_type=request.source_type,
                source_name=request.name or feed_url,
                content=f"{title} {summary}".strip(),
                url=link,
                published_at=_node_text(entry, "atom:updated", ns),
                metadata={"feed_url": feed_url},
            )
        )
    return [row for row in rows if row.content]


def _node_text(node: ET.Element, name: str, ns: dict[str, str] | None = None) -> str:
    child = node.find(name, ns or {})
    return "".join(child.itertext()).strip() if child is not None else ""


def _strip(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"(?is)<[^>]+>", " ", value or "")).strip()
