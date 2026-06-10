from __future__ import annotations

import html
import time
from typing import Any
from urllib.parse import quote, urlparse

from blackgrey_agent.connectors.base import CollectRequest, CollectResult
from blackgrey_agent.connectors.browser import (
    SCREENSHOT_DIR,
    dedupe_strings,
    has_browser_credentials,
    new_browser_context,
    parse_timeout_ms,
    run_browser_collect,
    safe_filename,
)
from blackgrey_agent.connectors.payloads import as_list, first_text, nested_get, parse_payload_rows
from blackgrey_agent.connectors.web import clean_html, fetch_html, first_match, looks_like_url, page_title
from blackgrey_agent.models import RawItem


DEFAULT_STATE_PATH = "data/secrets/xhs_state.json"
DEFAULT_COOKIE_PATH = "data/secrets/xhs_cookie.txt"


class XHSConnector:
    source_type = "xhs"
    display_name = "小红书"

    def collect(self, request: CollectRequest) -> CollectResult:
        mode = first_text(request.options.get("mode")).lower()
        rows = parse_payload_rows(request)
        keyword = _keyword_from_request(request)
        if mode == "browser" or (keyword and not rows and not looks_like_url(request.target)):
            return _collect_browser(request)

        items = _rows_to_items(rows, request)
        errors: list[str] = []

        if not items and looks_like_url(request.target):
            try:
                _, html_text = fetch_html(request.target, cookie=first_text(request.options.get("cookie")))
                row = _extract_public_page_row(html_text, request.target)
                items = _rows_to_items([row], request)
            except Exception as exc:
                errors.append(f"{request.target}: {type(exc).__name__}: {exc}")

        if not items and not errors:
            errors.append("未提供小红书关键词、导入内容或公开 URL；实时搜索需要先保存合法登录态。")
        return CollectResult(request.source_type, request.name, request.target, items, error="; ".join(errors))


def _collect_browser(request: CollectRequest) -> CollectResult:
    missing = _missing_browser_prerequisite(request)
    if missing:
        return CollectResult(request.source_type, request.name, request.target, [], status="failed", error=missing)
    return run_browser_collect(request, _collect_browser_async, "小红书")


async def _collect_browser_async(request: CollectRequest) -> list[RawItem]:
    from playwright.async_api import async_playwright

    keyword = _keyword_from_request(request)
    if not keyword:
        raise ValueError("小红书实时搜索需要输入关键词。")

    limit = max(1, min(int(request.options.get("limit") or 20), 80))
    scroll_times = max(1, min(int(request.options.get("scroll_times") or 3), 10))
    timeout_ms = parse_timeout_ms(request.options)

    async with async_playwright() as playwright:
        browser, context = await new_browser_context(playwright, request.options, ".xiaohongshu.com", DEFAULT_STATE_PATH, DEFAULT_COOKIE_PATH)
        try:
            page = await context.new_page()
            search_url = f"https://www.xiaohongshu.com/search_result?keyword={quote(keyword)}&source=web_explore_feed"
            await page.goto(search_url, wait_until="domcontentloaded", timeout=timeout_ms)
            if _is_login_url(page.url):
                raise ValueError("小红书要求登录或登录态已过期")
            await page.wait_for_timeout(2500)
            for _ in range(scroll_times):
                await page.mouse.wheel(0, 1200)
                await page.wait_for_timeout(1200)
            rows = await page.evaluate(
                """(limit) => {
                  const anchors = Array.from(document.querySelectorAll('a[href*="/explore/"]'));
                  const seen = new Set();
                  const rows = [];
                  for (const a of anchors) {
                    const href = a.href || a.getAttribute('href') || '';
                    if (!href || seen.has(href)) continue;
                    seen.add(href);
                    const card = a.closest('section, article, div[class*="note"], div[class*="card"], div[class*="cover"]') || a;
                    const text = (card.innerText || a.innerText || '').replace(/\\s+/g, ' ').trim();
                    const img = card.querySelector('img');
                    const title = (a.getAttribute('title') || (img && img.alt) || text.split(' ').slice(0, 18).join(' ')).trim();
                    rows.push({url: href, title, desc: text, content: text, dom_index: rows.length});
                    if (rows.length >= limit) break;
                  }
                  return rows;
                }""",
                limit,
            )
            screenshots = await _save_card_screenshots(page, keyword, len(rows))
            for row in rows:
                if isinstance(row, dict):
                    screenshot = screenshots.get(int(row.get("dom_index") or 0))
                    if screenshot:
                        row["screenshot_path"] = screenshot["path"]
                        row["screenshot_url"] = screenshot["url"]
            return _rows_to_items([row for row in rows if isinstance(row, dict)], request)
        finally:
            await browser.close()


async def _save_card_screenshots(page: Any, keyword: str, count: int) -> dict[int, dict[str, str]]:
    safe_keyword = safe_filename(keyword)[:48] or "keyword"
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    anchors = page.locator('a[href*="/explore/"]')
    screenshots: dict[int, dict[str, str]] = {}
    max_cards = min(count, 12)
    for index in range(max_cards):
        try:
            anchor = anchors.nth(index)
            card = anchor.locator("xpath=ancestor-or-self::*[self::section or self::article or contains(@class,'note') or contains(@class,'card') or contains(@class,'cover')][1]")
            target = card if await card.count() else anchor
            name = f"xhs_{safe_keyword}_{int(time.time() * 1000)}_{index + 1}.png"
            path = SCREENSHOT_DIR / name
            await target.screenshot(path=str(path))
            screenshots[index] = {"path": str(path), "url": f"/artifacts/screenshots/{name}"}
        except Exception:
            continue
    return screenshots


def _rows_to_items(rows: list[dict[str, Any]], request: CollectRequest) -> list[RawItem]:
    items: list[RawItem] = []
    for row in _expand_rows(rows):
        item = _row_to_item(row, request)
        if item and item.content:
            items.append(item)
    return items


def _expand_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    expanded: list[dict[str, Any]] = []
    for row in rows:
        data = row.get("data")
        if isinstance(data, dict):
            if isinstance(data.get("items"), list):
                expanded.extend(item for item in data["items"] if isinstance(item, dict))
                continue
            if isinstance(data.get("notes"), list):
                expanded.extend(item for item in data["notes"] if isinstance(item, dict))
                continue
        for key in ("items", "notes", "list", "result"):
            value = row.get(key)
            if isinstance(value, list):
                expanded.extend(item for item in value if isinstance(item, dict))
                break
        else:
            expanded.append(row)
    return expanded


def _row_to_item(row: dict[str, Any], request: CollectRequest) -> RawItem | None:
    note_card = row.get("note_card") if isinstance(row.get("note_card"), dict) else {}
    user = note_card.get("user") if isinstance(note_card.get("user"), dict) else {}
    interact = note_card.get("interact_info") if isinstance(note_card.get("interact_info"), dict) else {}
    title = first_text(row.get("title"), note_card.get("title"), row.get("display_title"), row.get("content"))
    desc = first_text(row.get("desc"), note_card.get("desc"), row.get("description"), row.get("content"))
    note_id = first_text(row.get("note_id"), row.get("id"), note_card.get("note_id"))
    xsec_token = first_text(row.get("xsec_token"), row.get("xsecToken"))
    url = first_text(row.get("note_url"), row.get("url"), row.get("link"))
    if not url and note_id:
        suffix = f"?xsec_token={xsec_token}" if xsec_token else ""
        url = f"https://www.xiaohongshu.com/explore/{note_id}{suffix}"

    author = first_text(row.get("nickname"), row.get("author"), nested_get(row, "user", "nickname"), user.get("nickname"))
    user_id = first_text(row.get("user_id"), nested_get(row, "user", "user_id"), user.get("user_id"))
    tags = _extract_tags(row, note_card)
    published_at = first_text(row.get("upload_time"), row.get("published_at"), row.get("time"), note_card.get("time"))
    metrics = _extract_metrics(row, interact)

    parts = [
        f"标题: {title}" if title else "",
        f"正文: {desc}" if desc and desc != title else "",
        f"作者: {author}" if author else "",
        f"标签: {'、'.join(tags)}" if tags else "",
        _format_metrics(metrics),
    ]
    content = " ".join(part for part in parts if part).strip()
    if not content:
        return None
    return RawItem(
        source_type=request.source_type,
        source_name=request.name or "小红书",
        content=content,
        url=url,
        author=author,
        published_at=published_at,
        metadata={
            "platform": "xhs",
            "keyword": _keyword_from_request(request),
            "note_id": note_id,
            "user_id": user_id,
            "xsec_token_present": bool(xsec_token),
            "tags": tags,
            "metrics": metrics,
            "screenshot_path": first_text(row.get("screenshot_path")),
            "screenshot_url": first_text(row.get("screenshot_url")),
            "screenshot_scope": "result_card" if row.get("screenshot_path") else "",
            "raw_keys": sorted(row.keys()),
        },
    )


def _extract_tags(row: dict[str, Any], note_card: dict[str, Any]) -> list[str]:
    tags = [str(item).strip() for item in as_list(row.get("tags") or row.get("tag_list")) if str(item).strip()]
    tag_list = note_card.get("tag_list")
    if isinstance(tag_list, list):
        for tag in tag_list:
            if isinstance(tag, dict):
                value = first_text(tag.get("name"), tag.get("tag_name"))
            else:
                value = first_text(tag)
            if value:
                tags.append(value)
    return dedupe_strings(tags)


def _extract_metrics(row: dict[str, Any], interact: dict[str, Any]) -> dict[str, str]:
    mapping = {
        "liked_count": ("liked_count", "点赞"),
        "collected_count": ("collected_count", "收藏"),
        "comment_count": ("comment_count", "评论"),
        "share_count": ("share_count", "分享"),
    }
    metrics = {}
    for key, (legacy_key, label) in mapping.items():
        value = first_text(row.get(key), row.get(legacy_key), interact.get(key), interact.get(legacy_key))
        if value:
            metrics[label] = value
    return metrics


def _format_metrics(metrics: dict[str, str]) -> str:
    if not metrics:
        return ""
    return "互动: " + " ".join(f"{key}{value}" for key, value in metrics.items())


def _extract_public_page_row(html_text: str, url: str) -> dict[str, Any]:
    title = page_title(html_text)
    description = first_match(html_text, r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']')
    if not description:
        description = first_match(html_text, r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\'](.*?)["\']')
    note_id = ""
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 2 and parts[-2] in {"explore", "discovery", "item"}:
        note_id = parts[-1]
    return {
        "note_id": note_id,
        "url": url,
        "title": title,
        "desc": html.unescape(description) or clean_html(html_text)[:1200],
    }


def _keyword_from_request(request: CollectRequest) -> str:
    return first_text(request.options.get("keyword"), request.target if not looks_like_url(request.target) else "")


def _missing_browser_prerequisite(request: CollectRequest) -> str:
    if not _keyword_from_request(request):
        return "小红书实时搜索需要输入关键词。"
    if has_browser_credentials(request.options, DEFAULT_STATE_PATH, DEFAULT_COOKIE_PATH):
        return ""
    return "小红书实时搜索需要先保存合法登录态：可在前端“采集-平台授权”完成登录授权，或运行 scripts/save_browser_state.py --platform xhs。"


def _is_login_url(url: str) -> bool:
    lowered = (url or "").lower()
    return "login" in lowered or "passport" in lowered
