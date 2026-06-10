"""connectors 共享的公开网页抓取与 HTML 清洗工具。"""

from __future__ import annotations

import html
import re
import urllib.request
from urllib.parse import urlparse


USER_AGENT = "blackgrey-agent/1.0 intelligence-research"
MAX_FETCH_BYTES = 1024 * 1024
FETCH_TIMEOUT = 12


def looks_like_url(value: str) -> bool:
    parsed = urlparse(value or "")
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def fetch_html(url: str, cookie: str = "") -> tuple[str, str]:
    """抓取公开页面，返回 (content_type, 原始文本)。仅允许 http(s)。"""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("仅支持 http(s) URL")
    headers = {"User-Agent": USER_AGENT}
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as response:
        content_type = response.headers.get("content-type", "")
        raw = response.read(MAX_FETCH_BYTES)
    return content_type, raw.decode("utf-8", errors="ignore")


def fetch_page_text(url: str, cookie: str = "") -> tuple[str, str]:
    """抓取公开页面并清洗为纯文本，返回 (title, body)。非文本类型返回空。"""
    content_type, text = fetch_html(url, cookie)
    if content_type and not any(kind in content_type for kind in ("text", "html", "xml")):
        return "", ""
    return page_title(text), clean_html(text)


def page_title(html_text: str) -> str:
    return html.unescape(first_match(html_text, r"<title[^>]*>(.*?)</title>"))


def first_match(text: str, pattern: str) -> str:
    match = re.search(pattern, text or "", flags=re.I | re.S)
    return match.group(1).strip() if match else ""


def clean_html(value: str) -> str:
    value = re.sub(r"(?is)<script.*?>.*?</script>", " ", value or "")
    value = re.sub(r"(?is)<style.*?>.*?</style>", " ", value)
    value = re.sub(r"(?is)<[^>]+>", " ", value)
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()
