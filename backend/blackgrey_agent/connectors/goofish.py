from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlencode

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
from blackgrey_agent.connectors.web import fetch_page_text, looks_like_url
from blackgrey_agent.models import RawItem


SEARCH_API_FRAGMENT = "/h5/mtop.taobao.idlemtopsearch.pc.search/1.0/"
DEFAULT_STATE_PATH = "data/secrets/goofish_state.json"
DEFAULT_COOKIE_PATH = "data/secrets/goofish_cookie.txt"


class GoofishConnector:
    source_type = "goofish"
    display_name = "闲鱼"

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
                _, text = fetch_page_text(request.target)
                items = _rows_to_items([{"url": request.target, "content": text[:6000]}], request)
            except Exception as exc:
                errors.append(f"{request.target}: {type(exc).__name__}: {exc}")

        if not items and not errors:
            errors.append("未提供闲鱼关键词、导入内容或公开 URL；实时搜索需要先保存合法登录态。")
        return CollectResult(request.source_type, request.name, request.target, items, error="; ".join(errors))


def _collect_browser(request: CollectRequest) -> CollectResult:
    missing = _missing_browser_prerequisite(request)
    if missing:
        return CollectResult(request.source_type, request.name, request.target, [], status="failed", error=missing)
    return run_browser_collect(request, _collect_browser_async, "闲鱼")


async def _collect_browser_async(request: CollectRequest) -> list[RawItem]:
    from playwright.async_api import async_playwright

    keyword = _keyword_from_request(request)
    if not keyword:
        raise ValueError("mode=browser 需要 target 或 options.keyword")

    max_pages = max(1, min(int(request.options.get("max_pages") or 1), 5))
    timeout_ms = parse_timeout_ms(request.options)

    async with async_playwright() as playwright:
        browser, context = await new_browser_context(playwright, request.options, ".goofish.com", DEFAULT_STATE_PATH, DEFAULT_COOKIE_PATH)
        try:
            page = await context.new_page()
            search_url = "https://www.goofish.com/search?" + urlencode({"q": keyword})
            async with page.expect_response(_is_search_response, timeout=timeout_ms) as response_info:
                await page.goto(search_url, wait_until="domcontentloaded", timeout=timeout_ms)
            if _is_login_url(page.url):
                raise ValueError("闲鱼要求登录或登录态已过期")
            responses = [await response_info.value]
            screenshot = await _save_page_screenshot(page, "goofish", keyword)
            for _ in range(max_pages - 1):
                next_button = page.locator("button[class*='search-pagination-arrow-container']:not([disabled])").last
                if not await next_button.count():
                    break
                try:
                    async with page.expect_response(_is_search_response, timeout=timeout_ms) as next_response_info:
                        await next_button.click(timeout=timeout_ms)
                    responses.append(await next_response_info.value)
                except Exception:
                    break
            rows = []
            for response in responses:
                if getattr(response, "ok", False):
                    rows.append(await response.json())
            items = _rows_to_items(rows, request)
            if screenshot:
                for item in items:
                    item.metadata["screenshot_path"] = screenshot["path"]
                    item.metadata["screenshot_url"] = screenshot["url"]
                    item.metadata["screenshot_scope"] = "search_page"
            return items
        finally:
            await browser.close()


async def _save_page_screenshot(page: Any, platform: str, keyword: str) -> dict[str, str]:
    safe_keyword = safe_filename(keyword)[:48] or "keyword"
    name = f"{platform}_{safe_keyword}_{int(time.time() * 1000)}.png"
    path = SCREENSHOT_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(path), full_page=False)
    return {"path": str(path), "url": f"/artifacts/screenshots/{name}"}


def _is_search_response(response: Any) -> bool:
    request = getattr(response, "request", None)
    method = getattr(request, "method", "")
    return SEARCH_API_FRAGMENT in getattr(response, "url", "") and method == "POST"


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
        result_list = nested_get(row, "data", "resultList")
        if isinstance(result_list, list):
            expanded.extend(item for item in result_list if isinstance(item, dict))
            continue
        for key in ("items", "data", "result", "list"):
            value = row.get(key)
            if isinstance(value, list):
                expanded.extend(item for item in value if isinstance(item, dict))
                break
        else:
            expanded.append(row)
    return expanded


def _row_to_item(row: dict[str, Any], request: CollectRequest) -> RawItem | None:
    ex_content = nested_get(row, "data", "item", "main", "exContent", default={})
    click_args = nested_get(row, "data", "item", "main", "clickParam", "args", default={})
    main = nested_get(row, "data", "item", "main", default={})
    if not isinstance(ex_content, dict):
        ex_content = {}
    if not isinstance(click_args, dict):
        click_args = {}
    if not isinstance(main, dict):
        main = {}

    source = ex_content if ex_content else row
    title = first_text(source.get("title"), source.get("商品标题"), row.get("title"), row.get("content"))
    desc = first_text(source.get("desc"), source.get("description"), row.get("desc"), row.get("content"))
    price = _format_price(source.get("price") or row.get("price") or row.get("当前售价") or row.get("商品价格"))
    area = first_text(source.get("area"), row.get("area"), row.get("发货地区"), row.get("location"))
    author = first_text(source.get("userNickName"), row.get("seller"), row.get("卖家昵称"), row.get("author"))
    url = _normalize_goofish_url(first_text(main.get("targetUrl"), row.get("url"), row.get("link"), row.get("商品链接")))
    item_id = first_text(source.get("itemId"), row.get("item_id"), row.get("商品ID"), row.get("id"))
    published_at = _format_publish_time(click_args.get("publishTime") or row.get("published_at") or row.get("发布时间"))
    tags = _extract_tags(source, click_args, row)

    parts = [
        f"标题: {title}" if title else "",
        f"描述: {desc}" if desc and desc != title else "",
        f"价格: {price}" if price else "",
        f"地区: {area}" if area else "",
        f"卖家: {author}" if author else "",
        f"标签: {'、'.join(tags)}" if tags else "",
    ]
    content = " ".join(part for part in parts if part).strip()
    if not content:
        return None
    return RawItem(
        source_type=request.source_type,
        source_name=request.name or "闲鱼",
        content=content,
        url=url,
        author=author,
        published_at=published_at,
        metadata={
            "platform": "goofish",
            "keyword": _keyword_from_request(request),
            "item_id": item_id,
            "price": price,
            "area": area,
            "tags": tags,
            "raw_keys": sorted(row.keys()),
        },
    )


def _format_price(value: Any) -> str:
    if isinstance(value, list):
        text = "".join(str(item.get("text", "")) for item in value if isinstance(item, dict))
    else:
        text = str(value or "")
    text = text.replace("当前价", "").strip()
    if text and "万" in text:
        try:
            number = float(text.replace("¥", "").replace("万", "").strip()) * 10000
            return f"¥{number:.0f}"
        except ValueError:
            pass
    return text


def _extract_tags(source: dict[str, Any], click_args: dict[str, Any], row: dict[str, Any]) -> list[str]:
    tags = [str(item).strip() for item in as_list(row.get("tags") or row.get("商品标签")) if str(item).strip()]
    if click_args.get("tag") == "freeship":
        tags.append("包邮")
    tag_list = nested_get(source, "fishTags", "r1", "tagList", default=[])
    if isinstance(tag_list, list):
        for tag in tag_list:
            content = nested_get(tag, "data", "content")
            if content:
                tags.append(str(content))
    return dedupe_strings(tags)


def _format_publish_time(value: Any) -> str:
    text = first_text(value)
    if not text:
        return ""
    if text.isdigit() and len(text) >= 12:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(text) / 1000))
    return text


def _normalize_goofish_url(url: str) -> str:
    if url.startswith("fleamarket://"):
        return url.replace("fleamarket://", "https://www.goofish.com/", 1)
    return url


def _keyword_from_request(request: CollectRequest) -> str:
    return first_text(request.options.get("keyword"), request.target if not looks_like_url(request.target) else "")


def _missing_browser_prerequisite(request: CollectRequest) -> str:
    if not _keyword_from_request(request):
        return "闲鱼实时搜索需要输入关键词。"
    if has_browser_credentials(request.options, DEFAULT_STATE_PATH, DEFAULT_COOKIE_PATH):
        return ""
    return "闲鱼实时搜索需要先保存合法登录态：可在前端“采集-平台授权”完成登录授权，或运行 scripts/save_browser_state.py --platform goofish。"


def _is_login_url(url: str) -> bool:
    lowered = (url or "").lower()
    return "passport.goofish.com" in lowered or "mini_login" in lowered
