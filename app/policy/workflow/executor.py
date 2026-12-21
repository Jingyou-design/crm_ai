import json
import re
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from lxml import html

from app.policy.api.schema import (
    CrawledArticle,
    RequestField,
    RuleExecuteRequest,
    RuleExecuteResponse,
    SectionRuleField,
    ValueSelectorField,
)
from app.policy.config.tls import create_crawler_ssl_context

DEFAULT_HEADERS = {"User-Agent": "Mozilla/5.0"}
DATE_PATTERN = re.compile(
    r"(?<!\d)(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?(?!\d)"
)
DAY_FIRST_DATE_PATTERN = re.compile(r"(?<!\d)(\d{1,2})\s+(\d{4})[-/.](\d{1,2})(?!\d)")


def _allowed(url: str, hosts: list[str]) -> bool:
    return urlparse(url).hostname in hosts


def _json_path(value: Any, path: str | None) -> Any:
    for part in (path or "").removeprefix("$.").split("."):
        if part:
            if isinstance(value, list) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            elif isinstance(value, dict) and part in value:
                value = value[part]
            else:
                raise ValueError(
                    f"JSON路径不存在：{path}；当前响应片段：{json.dumps(value, ensure_ascii=False)[:1000]}"
                )
    return value


def _select(node: Any, selector_type: str, selector: str) -> list[Any]:
    if selector_type == "xpath":
        result = node.xpath(selector)
    elif selector_type == "css":
        result = node.cssselect(selector)
    else:
        result = _json_path(node, selector)
    return result if isinstance(result, list) else [result]


def _value(item: Any, selector_type: str, field: ValueSelectorField) -> str:
    selected = _select(item, selector_type, field.selector)
    if not selected or selected[0] is None:
        return ""
    node = selected[0]
    if isinstance(node, (str, int, float, bool)):
        value = str(node).strip()
    elif field.attribute == "text":
        value = " ".join(" ".join(node.itertext()).split())
    else:
        value = str(node.get(field.attribute, "")).strip()
    return field.template.format(value=value) if field.template else value


def _date_value(
    item: Any, selector_type: str, field: ValueSelectorField | None
) -> str | None:
    candidates = [_value(item, selector_type, field)] if field else []
    for candidate in candidates:
        if candidate.isdigit() and len(candidate) in (10, 13):
            timestamp = int(candidate) / (1000 if len(candidate) == 13 else 1)
            try:
                return datetime.fromtimestamp(timestamp, UTC).date().isoformat()
            except OverflowError, OSError, ValueError:
                continue
        matches = list(DATE_PATTERN.finditer(candidate))
        if matches:
            match = matches[0]
            try:
                return date(*(int(part) for part in match.groups())).isoformat()
            except ValueError:
                pass
        day_first = DAY_FIRST_DATE_PATTERN.search(candidate)
        if day_first:
            day, year, month = (int(part) for part in day_first.groups())
            try:
                return date(year, month, day).isoformat()
            except ValueError:
                pass
    return None


def _parse_items(
    section: SectionRuleField,
    payload: Any,
    base_url: str,
) -> list[CrawledArticle]:
    if section.response_type == "html":
        source = html.fromstring(payload)
        for script in source.xpath(
            "//script[@type='text/xml' and contains(text(), '<a')]"
        ):
            fragment_text = script.text.removeprefix("<![CDATA[").removesuffix("]]>")
            fragment = html.fromstring(fragment_text)
            source.append(fragment)
    elif section.content_path:
        embedded = _json_path(payload, section.content_path)
        source = html.fromstring(embedded)
    else:
        source = payload

    items = _select(source, section.items.selector_type, section.items.selector)
    articles: list[CrawledArticle] = []
    for item in items:
        title = _value(item, section.items.selector_type, section.fields.title)
        href = _value(item, section.items.selector_type, section.fields.url)
        if not title or not href:
            continue
        article_url = urljoin(base_url, href)
        if urlparse(article_url).scheme not in {"http", "https"}:
            raise ValueError(f"栏目 {section.name} 解析到非 HTTP 详情链接：{href}")
        published_at = _date_value(
            item, section.items.selector_type, section.fields.date
        )
        articles.append(
            CrawledArticle(
                section=section.name,
                title=title,
                url=article_url,
                date=published_at,
            )
        )
    return articles


def _page_request(section: SectionRuleField, page: int) -> RequestField:
    request = section.request
    pagination = section.pagination
    if not pagination:
        return request
    params, body = dict(request.params), dict(request.body)
    location = pagination.location or (
        "body" if pagination.parameter in body else "params"
    )
    values, other = (body, params) if location == "body" else (params, body)
    other.pop(pagination.parameter, None)
    if pagination.encoding == "json_string" or pagination.parameter == "paramJson":
        values[pagination.parameter] = json.dumps(
            {
                pagination.page_field: page,
                pagination.page_size_field: pagination.page_size,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    else:
        values[pagination.parameter] = str(page)
        if pagination.page_size_field in values:
            values[pagination.page_size_field] = str(pagination.page_size)
    url = (
        str(httpx.URL(request.url).copy_remove_param(pagination.parameter))
        if location == "body"
        else request.url
    )
    return request.model_copy(update={"url": url, "params": params, "body": body})


async def _request(
    client: httpx.AsyncClient,
    request: RequestField,
    allowed_hosts: list[str],
) -> httpx.Response:
    outgoing = client.build_request(
        request.method,
        request.url,
        params=request.params or None,
        headers={**DEFAULT_HEADERS, **request.headers},
        data=request.body or None,
    )
    for _ in range(client.max_redirects + 1):
        if not _allowed(str(outgoing.url), allowed_hosts):
            raise ValueError(f"请求主机不在允许范围：{outgoing.url}")
        response = await client.send(outgoing, follow_redirects=False)
        if len(response.content) > 5 * 1024 * 1024:
            raise ValueError("响应超过5MB限制")
        if response.next_request is None:
            response.raise_for_status()
            return response
        outgoing = response.next_request
    raise ValueError("重定向次数超过限制")


def _payload(response: httpx.Response, section: SectionRuleField) -> Any:
    if section.response_type == "json":
        payload = response.json()
    else:
        if not response.charset_encoding:
            match = re.search(
                rb"charset\s*=\s*['\"]?([\w-]+)", response.content[:4096], re.IGNORECASE
            )
            if match:
                response.encoding = match.group(1).decode("ascii")
        payload = response.text
    return payload


async def execute_rule(request: RuleExecuteRequest) -> RuleExecuteResponse:
    """使用通用执行器运行规则；不调用Agent或沙盒。"""
    rule = request.rule
    articles: list[CrawledArticle] = []
    seen: set[str] = set()
    async with httpx.AsyncClient(
        verify=create_crawler_ssl_context(), timeout=30
    ) as client:
        for initial in rule.initial_requests:
            await _request(client, initial, rule.allowed_hosts)
        for section in rule.sections:
            page = section.pagination.start if section.pagination else 1
            for page_index in range(request.max_pages):
                response = await _request(
                    client,
                    _page_request(section, page),
                    rule.allowed_hosts,
                )
                page_items = _parse_items(
                    section, _payload(response, section), str(response.url)
                )
                if not page_items:
                    if page_index == 0:
                        raise ValueError(
                            f"栏目 {section.name} 首屏未解析到有效条目，需检查规则或确认栏目为空"
                        )
                    break
                for article in page_items:
                    if article.url not in seen:
                        seen.add(article.url)
                        articles.append(article)
                if not section.pagination:
                    break
                page += 1

    return RuleExecuteResponse(items=articles)


__all__ = ["execute_rule"]
