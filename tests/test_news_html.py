import json

import pytest
from pydantic import ValidationError

from app.policy.api.schema import GenerationDraftField, NewsGenerateResponse
from app.policy.tools import generation_store
from app.policy.workflow import generation


def test_news_requires_html_rich_text():
    with pytest.raises(ValidationError):
        NewsGenerateResponse(
            notification_id=1,
            title="测试",
            content_html="## Markdown 标题",
        )

    response = NewsGenerateResponse(
        notification_id=1,
        title="测试",
        content_html="<p>正文</p>",
    )
    assert response.content_html == "<p>正文</p>"


def test_get_draft_reads_new_html_news(monkeypatch):
    monkeypatch.setattr(
        generation_store,
        "get_draft",
        lambda item_id: {
            "id": item_id,
            "channel": "news",
            "source_url": "https://example.gov.cn/1",
            "draft_json": json.dumps(
                {
                    "notification_id": 1,
                    "title": "新新闻",
                    "digest": "",
                    "content_html": "<p>正文</p>",
                }
            ),
            "media_id": None,
            "published_at": None,
            "sync_pending": False,
        },
    )
    draft = generation.get_draft(201)
    assert draft.body == "<p>正文</p>"
    assert isinstance(draft.article, NewsGenerateResponse)


def test_get_draft_reads_legacy_markdown_news(monkeypatch):
    monkeypatch.setattr(
        generation_store,
        "get_draft",
        lambda item_id: {
            "id": item_id,
            "channel": "news",
            "source_url": "https://example.gov.cn/1",
            "draft_json": json.dumps(
                {
                    "notification_id": 1,
                    "title": "旧新闻",
                    "digest": "",
                    "content_markdown": "## 旧正文",
                }
            ),
            "media_id": None,
            "published_at": None,
            "sync_pending": False,
        },
    )
    draft = generation.get_draft(202)
    assert draft.body == "## 旧正文"
    assert draft.article.content_markdown == "## 旧正文"


def test_get_draft_preserves_wechat_fields(monkeypatch):
    monkeypatch.setattr(
        generation_store,
        "get_draft",
        lambda item_id: {
            "id": item_id,
            "channel": "wechat",
            "source_url": "https://example.gov.cn/1",
            "draft_json": json.dumps(
                {
                    "notification_id": 1,
                    "title": "公众号",
                    "digest": "摘要",
                    "content_html": "<p>公众号正文</p>",
                    "author": "编辑",
                    "thumb_media_id": "thumb-1",
                    "cover_url": "",
                    "template_articles": [
                        {"title": "模板", "content_html": "<p>模板正文</p>"}
                    ],
                }
            ),
            "media_id": None,
            "published_at": None,
            "sync_pending": False,
        },
    )
    draft = generation.get_draft(203)
    assert draft.channel == "wechat"
    assert draft.article.author == "编辑"
    assert draft.article.thumb_media_id == "thumb-1"
    assert draft.article.template_articles[0].title == "模板"
