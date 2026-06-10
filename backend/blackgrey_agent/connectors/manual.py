from __future__ import annotations

import mimetypes
from typing import Any

from blackgrey_agent.connectors.base import CollectRequest, CollectResult
from blackgrey_agent.connectors.payloads import parse_payload_rows
from blackgrey_agent.connectors.web import fetch_page_text, looks_like_url
from blackgrey_agent.models import RawItem


class ManualConnector:
    source_type = "manual_upload"
    display_name = "手动上传"

    def collect(self, request: CollectRequest) -> CollectResult:
        rows = parse_payload_rows(request)
        rows.extend(_operator_rows(request))
        items = []
        errors = []
        for row in rows:
            if _row_kind(row) == "link":
                item, error = _link_to_raw(row, request)
                if error:
                    errors.append(error)
                if item:
                    items.append(item)
                continue
            if _row_kind(row) == "image":
                items.append(_image_to_raw(row, request))
                continue
            items.append(_row_to_raw(row, request))
        items = [item for item in items if item.content]
        return CollectResult(request.source_type, request.name, request.target, items, error="; ".join(errors))


def _row_to_raw(row: dict[str, Any], request: CollectRequest) -> RawItem:
    text = str(row.get("content") or row.get("text") or row.get("message") or row.get("body") or "").strip()
    return RawItem(
        source_type=request.source_type,
        source_name=str(row.get("source_name") or row.get("source") or request.name),
        content=text,
        url=str(row.get("url") or row.get("link") or ""),
        author=str(row.get("author") or row.get("from") or ""),
        published_at=str(row.get("published_at") or row.get("date") or ""),
        metadata={key: value for key, value in row.items() if key not in {"content", "text", "message", "body"}},
    )


def _operator_rows(request: CollectRequest) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    text = str(request.options.get("text") or "").strip()
    if text:
        rows.append({"type": "text", "content": text})
    links = request.options.get("links") or request.options.get("urls") or []
    if isinstance(links, str):
        links = [line.strip() for line in links.splitlines() if line.strip()]
    for link in links if isinstance(links, list) else []:
        rows.append({"type": "link", "url": str(link).strip()})
    images = request.options.get("images") or []
    if isinstance(images, str):
        images = [{"path": line.strip()} for line in images.splitlines() if line.strip()]
    for image in images if isinstance(images, list) else []:
        if isinstance(image, dict):
            rows.append({"type": "image", **image})
        else:
            rows.append({"type": "image", "path": str(image).strip()})
    if request.target.startswith(("http://", "https://")):
        rows.append({"type": "link", "url": request.target})
    return rows


def _row_kind(row: dict[str, Any]) -> str:
    kind = str(row.get("type") or row.get("kind") or "").lower()
    if kind in {"link", "url"}:
        return "link"
    if kind in {"image", "photo", "screenshot"}:
        return "image"
    url = str(row.get("url") or row.get("link") or "").strip()
    if url.startswith(("http://", "https://")) and not str(row.get("content") or "").strip():
        return "link"
    if row.get("image") or row.get("image_url") or row.get("image_path") or row.get("path"):
        path = str(row.get("image") or row.get("image_url") or row.get("image_path") or row.get("path") or "")
        if _looks_like_image(path):
            return "image"
    return "text"


def _link_to_raw(row: dict[str, Any], request: CollectRequest) -> tuple[RawItem | None, str]:
    url = str(row.get("url") or row.get("link") or "").strip()
    if not looks_like_url(url):
        return None, f"跳过非 http(s) 链接: {url}"
    try:
        title, text = fetch_page_text(url)
    except Exception as exc:
        return None, f"{url}: {type(exc).__name__}: {exc}"
    content = text[:6000] or str(row.get("content") or "").strip()
    if not content:
        return None, ""
    return (
        RawItem(
            source_type=request.source_type,
            source_name=str(row.get("source_name") or request.name or "手动链接"),
            content=content,
            url=url,
            metadata={"input_type": "link", "title": title},
        ),
        "",
    )


def _image_to_raw(row: dict[str, Any], request: CollectRequest) -> RawItem:
    path = str(row.get("path") or row.get("image_path") or row.get("image") or row.get("image_url") or "").strip()
    ocr_text = str(row.get("ocr_text") or row.get("text") or row.get("caption") or "").strip()
    title = str(row.get("title") or row.get("name") or "图片线索").strip()
    content = ocr_text or f"图片线索待 OCR 复核：{title} {path}".strip()
    return RawItem(
        source_type=request.source_type,
        source_name=str(row.get("source_name") or request.name or "手动图片"),
        content=content,
        url=path if path.startswith(("http://", "https://")) else "",
        metadata={"input_type": "image", "image_ref": path, "ocr_status": "provided" if ocr_text else "pending"},
    )


def _looks_like_image(value: str) -> bool:
    if value.startswith("data:image/"):
        return True
    guess = mimetypes.guess_type(value)[0] or ""
    return guess.startswith("image/") or value.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"))
