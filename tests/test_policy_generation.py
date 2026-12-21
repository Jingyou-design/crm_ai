from datetime import datetime, timezone
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app.main import app
from app.policy.api import generation_router
from app.policy.api.schema import (
    GenerationDraftField,
    GenerationItemField,
    NewsGenerateResponse,
    WorkbenchNewsItem,
    WorkbenchNewsPage,
    WorkbenchNewsReceipt,
)


def test_create_generation_task(monkeypatch):
    mocked = Mock(return_value=12)
    monkeypatch.setattr(generation_router.generation, "enqueue", mocked)

    response = TestClient(app).post(
        "/generation-tasks",
        json={
            "items": [
                {"notification_id": 101, "channel": "news"},
                {"notification_id": 101, "channel": "wechat"},
            ]
        },
    )

    assert response.status_code == 201
    assert response.json() == 12
    request = mocked.call_args.args[0]
    assert [(item.notification_id, item.channel) for item in request.items] == [
        (101, "news"),
        (101, "wechat"),
    ]


def test_task_list_route_is_not_exposed():
    assert TestClient(app).get("/generation-tasks").status_code == 405


def test_generation_items(monkeypatch):
    mocked = Mock(
        return_value=[
            GenerationItemField(
                id=201, title="新闻", channel="news", status="done",
                media_id=None, sync_pending=False,
            )
        ]
    )
    monkeypatch.setattr(generation_router.generation, "list_items", mocked)

    response = TestClient(app).get("/generation-tasks/12/items")

    assert response.status_code == 200
    assert response.json()[0]["channel"] == "news"
    mocked.assert_called_once_with(12)


def test_retry_generation_task(monkeypatch):
    mocked = Mock()
    monkeypatch.setattr(generation_router.generation, "retry", mocked)

    response = TestClient(app).post("/generation-tasks/12/retry", json={})

    assert response.status_code == 204
    mocked.assert_called_once_with(12)


def test_generation_draft(monkeypatch):
    article = NewsGenerateResponse(
        notification_id=101,
        title="新闻",
        content_html="<h1>正文</h1>",
    )
    mocked = Mock(
        return_value=GenerationDraftField(
            id=201,
            channel="news",
            title="新闻",
            body="<h1>正文</h1>",
            media_id=None,
            source_url="https://example.gov.cn/101",
            sync_pending=False,
            article=article,
        )
    )
    monkeypatch.setattr(generation_router.generation, "get_draft", mocked)

    response = TestClient(app).get("/generation-items/201/draft")

    assert response.status_code == 200
    assert response.json()["channel"] == "news"
    assert response.json()["body"] == "<h1>正文</h1>"
    mocked.assert_called_once_with(201)


def test_publish_workbench_news(monkeypatch):
    receipt = WorkbenchNewsReceipt(published_at=datetime(2026, 12, 21, tzinfo=timezone.utc))
    mocked = Mock(return_value=receipt)
    monkeypatch.setattr(generation_router.generation, "publish_workbench_news", mocked)

    response = TestClient(app).post(
        "/generation-items/201/workbench-publication",
        json={"title": "新闻", "body": "正文"},
    )

    assert response.status_code == 200
    assert "published_at" in response.json()
    request = mocked.call_args.args[1]
    assert request.title == "新闻"


def test_workbench_publications(monkeypatch):
    page = WorkbenchNewsPage(
        items=[
            WorkbenchNewsItem(
                id=1,
                title="新闻",
                body="正文",
                published_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
                source_url="https://example.gov.cn",
                source_name="测试来源",
            )
        ],
        next_before=None,
    )
    mocked = Mock(return_value=page)
    monkeypatch.setattr(generation_router.generation, "list_workbench_news", mocked)

    response = TestClient(app).get("/workbench-publications")

    assert response.status_code == 200
    assert response.json()["items"][0]["source_name"] == "测试来源"
    mocked.assert_called_once_with(None)
