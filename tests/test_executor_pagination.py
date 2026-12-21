import asyncio
import json
from typing import Literal
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx
import pytest

from app.policy.api.schema import CrawlerRuleField, RuleExecuteRequest, SectionRuleField
from app.policy.workflow import agent, executor


def _section(method, location, encoding, params, body, url):
    return SectionRuleField.model_validate(
        {
            "name": "通知公告",
            "request": {"method": method, "url": url, "params": params, "body": body},
            "response_type": "json",
            "items": {"selector_type": "json_path", "selector": "$.rows"},
            "fields": {
                "title": {"selector": "title"},
                "url": {
                    "selector": "id",
                    "template": "https://example.gov.cn/article/{value}",
                },
                "date": {"selector": "date"},
            },
            "pagination": {
                "parameter": "paramJson" if encoding == "json_string" else "page",
                "location": location,
                "encoding": encoding,
                "page_size": 25,
                "page_size_field": "rows",
            },
        }
    )


@pytest.mark.parametrize(
    ("method", "location", "encoding", "params", "body", "expected_location", "url"),
    [
        (
            "POST",
            None,
            "number",
            {"scope": "notice"},
            {"page": "1", "rows": "10", "keyword": "项目"},
            "body",
            "https://example.gov.cn/list",
        ),
        (
            "GET",
            None,
            "number",
            {"page": "1", "rows": "10", "scope": "notice"},
            {},
            "params",
            "https://example.gov.cn/list",
        ),
        (
            "POST",
            "body",
            "number",
            {"page": "9"},
            {"rows": "10", "keyword": "项目"},
            "body",
            "https://example.gov.cn/list",
        ),
        (
            "POST",
            "params",
            "number",
            {"page": "1", "rows": "10"},
            {"page": "9", "keyword": "项目"},
            "params",
            "https://example.gov.cn/list",
        ),
        (
            "GET",
            None,
            "json_string",
            {"scope": "notice"},
            {},
            "params",
            "https://example.gov.cn/list",
        ),
        (
            "POST",
            None,
            "json_string",
            {},
            {"paramJson": "{}", "keyword": "项目"},
            "body",
            "https://example.gov.cn/list",
        ),
        (
            "POST",
            "body",
            "number",
            {},
            {"page": "1", "rows": "10"},
            "body",
            "https://example.gov.cn/list?page=9&scope=notice",
        ),
    ],
)
def test_pagination_uses_one_location_and_preserves_filters(
    method: str,
    location: Literal["params", "body"] | None,
    encoding: str,
    params: dict[str, str],
    body: dict[str, str],
    expected_location: str,
    url: str,
) -> None:
    section = _section(method, location, encoding, params, body, url)
    original_rule = section.model_dump()
    pages = []

    def handle(request: httpx.Request) -> httpx.Response:
        query = dict(request.url.params)
        form = {
            key: values[0] for key, values in parse_qs(request.content.decode()).items()
        }
        values, other = (form, query) if expected_location == "body" else (query, form)
        parameter = section.pagination.parameter
        assert parameter not in other
        if encoding == "json_string":
            pagination = json.loads(values[parameter])
            page = pagination["pageNo"]
            assert pagination["rows"] == 25
        else:
            page = int(values[parameter])
            assert values["rows"] == "25"
        if "scope" in url or "scope" in params:
            assert query["scope"] == "notice"
        if "keyword" in body:
            assert form["keyword"] == "项目"
        pages.append(page)
        return httpx.Response(
            200,
            json={
                "rows": [
                    {"id": str(page), "title": f"通知{page}", "date": "2026-11-06"}
                ]
            },
        )

    original_client = httpx.AsyncClient
    with patch.object(
        executor.httpx,
        "AsyncClient",
        side_effect=lambda **kwargs: original_client(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    ):
        result = asyncio.run(
            executor.execute_rule(
                RuleExecuteRequest(
                    rule=CrawlerRuleField(
                        allowed_hosts=["example.gov.cn"], sections=[section]
                    ),
                    max_pages=2,
                )
            )
        )

    assert pages == [1, 2]
    assert [item.title for item in result.items] == ["通知1", "通知2"]
    assert all(item.date == "2026-11-06" for item in result.items)
    assert section.model_dump() == original_rule


def test_business_error_response_is_returned_to_agent() -> None:
    section = _section(
        "POST",
        None,
        "number",
        {},
        {"page": "1", "rows": "25"},
        "https://example.gov.cn/list",
    )
    rule = CrawlerRuleField(allowed_hosts=["example.gov.cn"], sections=[section])
    completed = []
    response = {
        "status": False,
        "title": "提示",
        "message": "500.1: No result defined for action and result input",
    }
    original_client = httpx.AsyncClient
    with patch.object(
        executor.httpx,
        "AsyncClient",
        side_effect=lambda **kwargs: original_client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response)),
            **kwargs,
        ),
    ):
        result = asyncio.run(
            agent._verify_rule_tool(completed).ainvoke(
                {"site": {"start_url": section.request.url}, "rule": rule.model_dump()}
            )
        )

    assert result["valid"] is False
    assert "500.1" in result["error"]
    assert "result input" in result["error"]
    assert not completed
