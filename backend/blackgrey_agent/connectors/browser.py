"""goofish / xhs 共享的合法浏览器会话工具。

只复用登录态解析、Cookie 注入、浏览器 context 创建等基础设施；
不包含任何签名逆向、验证码绕过或风控规避逻辑。
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

from blackgrey_agent.connectors.base import CollectRequest, CollectResult
from blackgrey_agent.connectors.payloads import first_text
from blackgrey_agent.models import RawItem


BROWSER_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
SCREENSHOT_DIR = Path("data/artifacts/screenshots")


def run_browser_collect(
    request: CollectRequest,
    collect_async: Callable[[CollectRequest], Awaitable[list[RawItem]]],
    platform_name: str,
) -> CollectResult:
    try:
        items = asyncio.run(collect_async(request))
        return CollectResult(request.source_type, request.name, request.target, items)
    except ImportError:
        return CollectResult(
            request.source_type,
            request.name,
            request.target,
            [],
            status="failed",
            error=f"未安装 playwright；请先安装 playwright 并保存{platform_name}登录态。",
        )
    except Exception as exc:
        return CollectResult(request.source_type, request.name, request.target, [], status="failed", error=f"{type(exc).__name__}: {exc}")


async def new_browser_context(playwright: Any, options: dict[str, Any], cookie_domain: str, default_state_path: str, default_cookie_path: str) -> tuple[Any, Any]:
    """启动浏览器并以用户合法提供的 storage_state / cookie 创建 context，返回 (browser, context)。"""
    storage_state = resolve_storage_state(options, default_state_path)
    cookie = resolve_cookie(options, default_cookie_path)
    browser = await playwright.chromium.launch(headless=parse_headless(options))
    context_args: dict[str, Any] = {"user_agent": BROWSER_USER_AGENT, "locale": "zh-CN"}
    if storage_state:
        context_args["storage_state"] = storage_state
    context = await browser.new_context(**context_args)
    if cookie and not storage_state:
        await context.add_cookies(cookie_header_to_playwright(cookie, cookie_domain))
    return browser, context


def has_browser_credentials(options: dict[str, Any], default_state_path: str, default_cookie_path: str) -> bool:
    return bool(resolve_storage_state(options, default_state_path) or resolve_cookie(options, default_cookie_path))


def resolve_storage_state(options: dict[str, Any], default_path: str) -> Any:
    state = options.get("storage_state")
    if isinstance(state, (dict, list)):
        return state
    if isinstance(state, str) and state.strip():
        text = state.strip()
        if text.startswith("{"):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
        file_path = Path(text)
        return str(file_path) if file_path.exists() and file_path.is_file() else None
    path = first_text(options.get("storage_state_path")) or default_path
    file_path = Path(path)
    if file_path.exists() and file_path.is_file():
        return str(file_path)
    return None


def resolve_cookie(options: dict[str, Any], default_path: str) -> str:
    cookie = first_text(options.get("cookie"))
    if cookie:
        return cookie
    path = first_text(options.get("cookie_path")) or default_path
    file_path = Path(path)
    if file_path.exists() and file_path.is_file():
        return file_path.read_text(encoding="utf-8", errors="ignore").strip()
    return ""


def cookie_header_to_playwright(cookie: str, domain: str) -> list[dict[str, Any]]:
    rows = []
    for part in cookie.split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if name:
            rows.append({"name": name, "value": value.strip(), "domain": domain, "path": "/"})
    return rows


def parse_headless(options: dict[str, Any]) -> bool:
    return str(options.get("headless", "true")).lower() not in {"0", "false", "no", "off"}


def parse_timeout_ms(options: dict[str, Any], default: int = 30000) -> int:
    return max(5000, int(options.get("timeout_ms") or default))


def safe_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.\-\u4e00-\u9fff]+", "_", value).strip("_")


def dedupe_strings(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result
