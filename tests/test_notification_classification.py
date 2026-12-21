import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.policy import database
from app.policy.api.schema import (
    CrawledArticle,
    CrawlerRuleField,
    NotificationQuery,
    RegisterSiteRequest,
    RuleExecuteResponse,
    SiteField,
    WechatSourceRequest,
)
from app.policy.workflow import notification_classification as classification
from app.policy.workflow import sync


@pytest.fixture
def site(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "crawler.db")
    database.initialize()
    return database.save_site(
        name="测试来源", start_url="https://example.gov.cn/", rule_json="{}"
    )


@pytest.fixture
def model(monkeypatch):
    model = SimpleNamespace(ainvoke=AsyncMock())
    monkeypatch.setattr(
        classification.LLMCreator, "get_llm", AsyncMock(return_value=model)
    )
    return model


def article(index):
    return {
        "section": "通知公告",
        "title": f"通知 {index}",
        "url": f"https://example.gov.cn/{index}",
        "date": datetime.now(UTC).date().isoformat(),
    }


def result(index, flag):
    return {"index": index, "is_project_application": flag}


def test_migration_defaults_history_to_false_and_preserves_results(site):
    database.save_notifications(site, [article(1)])
    with database.connect() as connection:
        connection.execute(
            "ALTER TABLE notifications DROP COLUMN is_project_application"
        )
    database.initialize()
    items, _ = database.list_notifications()
    assert items[0]["is_project_application"] == 0
    with database.connect() as connection:
        connection.execute("UPDATE notifications SET is_project_application = 1")
    database.initialize()
    items, _ = database.list_notifications()
    assert items[0]["is_project_application"] == 1


def test_only_new_titles_are_classified_and_existing_flags_are_preserved(site, model):
    database.save_notifications(
        site, [article(1), article(2) | {"is_project_application": True}]
    )
    other_site = database.save_site(
        name="另一来源", start_url="https://other.gov.cn/", rule_json="{}"
    )
    database.save_notifications(other_site, [article(3)])
    incoming = [article(1), article(2), article(3), article(4), article(3)]
    model.ainvoke.return_value = {"results": [result(1, False), result(0, True)]}

    stats = asyncio.run(classification.classify_and_save_notifications(site, incoming))

    assert stats == {"found": 4, "new": 2}
    messages = model.ainvoke.call_args.args[0]
    assert json.loads(messages[1]["content"]) == [
        {"index": 0, "title": "通知 3"},
        {"index": 1, "title": "通知 4"},
    ]
    items, _ = database.list_notifications(site_id=site)
    flags = {item["url"]: bool(item["is_project_application"]) for item in items}
    assert flags == {
        article(1)["url"]: False,
        article(2)["url"]: True,
        article(3)["url"]: True,
        article(4)["url"]: False,
    }
    assert all("is_project_application" not in item for item in incoming)

    repeated = asyncio.run(
        classification.classify_and_save_notifications(site, incoming)
    )
    assert repeated == {"found": 4, "new": 0}
    model.ainvoke.assert_awaited_once()
    assert database.list_notifications(site_id=site)[0] == items


@pytest.mark.parametrize(
    "results",
    [
        [],
        [result(0, True), result(0, False)],
        [result(1, True)],
        [result(-1, True)],
        [result(True, True)],
        [result(0, "false")],
    ],
)
def test_invalid_classification_does_not_insert_notifications(site, model, results):
    model.ainvoke.return_value = {"results": results}
    with pytest.raises(ValueError):
        asyncio.run(classification.classify_and_save_notifications(site, [article(1)]))
    assert database.list_notifications()[1] == 0


def test_model_failure_can_be_retried_as_new_data(site, model):
    model.ainvoke.side_effect = RuntimeError("模型连接失败")
    with pytest.raises(RuntimeError, match="模型连接失败"):
        asyncio.run(classification.classify_and_save_notifications(site, [article(1)]))
    assert database.list_notifications()[1] == 0

    model.ainvoke.side_effect = None
    model.ainvoke.return_value = {"results": [result(0, True)]}
    stats = asyncio.run(
        classification.classify_and_save_notifications(site, [article(1)])
    )
    assert stats["new"] == 1
    assert database.list_notifications()[0][0]["is_project_application"] == 1


def test_later_batch_failure_does_not_partially_save(site, model):
    model.ainvoke.side_effect = [
        {"results": [result(index, True) for index in range(50)]},
        {"results": []},
    ]
    with pytest.raises(ValueError, match="分类结果"):
        asyncio.run(
            classification.classify_and_save_notifications(
                site, [article(index) for index in range(51)]
            )
        )
    assert model.ainvoke.await_count == 2
    assert database.list_notifications()[1] == 0


@pytest.mark.parametrize("flag", [True, False])
def test_smart_filter_combines_with_query_and_pagination(site, flag):
    database.save_notifications(
        site,
        [
            article(1) | {"title": "设备更新申报", "is_project_application": flag},
            article(2) | {"is_project_application": flag},
            article(3) | {"is_project_application": not flag},
        ],
    )

    async def run(query):
        return await sync.list_notifications(NotificationQuery(**query))

    page = asyncio.run(run({"project_application_only": flag, "limit": 1}))
    assert page.total == 2
    assert len(page.items) == 1
    assert page.items[0].is_project_application is flag
    second = asyncio.run(
        run({"project_application_only": flag, "limit": 1, "offset": 1})
    )
    assert second.total == 2
    assert second.items[0].is_project_application is flag
    assert second.items[0].id != page.items[0].id
    filtered = asyncio.run(
        run(
            {
                "project_application_only": flag,
                "site_id": site,
                "source_type": "website",
                "section": "通知公告",
                "days": 1,
                "q": "设备更新",
                "unread_only": True,
            }
        )
    )
    assert filtered.total == 1
    assert filtered.items[0].is_project_application is flag
    database.mark_notification_read(filtered.items[0].id)
    assert (
        asyncio.run(run({"project_application_only": flag, "unread_only": True})).total
        == 1
    )
    assert (
        asyncio.run(
            run({"project_application_only": flag, "source_type": "wechat"})
        ).total
        == 0
    )
    all_items = asyncio.run(run({}))
    assert all_items.total == 3
    assert {item.is_project_application for item in all_items.items} == {True, False}


@pytest.mark.parametrize("source_type", ["website", "wechat"])
@pytest.mark.parametrize("register", [False, True])
def test_registration_and_refresh_both_classify_new_data(
    site, model, monkeypatch, source_type, register
):
    rule = CrawlerRuleField.model_validate(
        {
            "allowed_hosts": ["example.gov.cn"],
            "sections": [
                {
                    "name": "通知公告",
                    "request": {"url": "https://example.gov.cn/"},
                    "response_type": "html",
                    "items": {"selector_type": "css", "selector": "li"},
                    "fields": {
                        "title": {"selector": "a"},
                        "url": {"selector": "a", "attribute": "href"},
                    },
                }
            ],
        }
    )
    database.save_site(
        name="测试来源",
        start_url="https://example.gov.cn/",
        rule_json=rule.model_dump_json(),
    )
    monkeypatch.setattr(sync, "_sync_lock", asyncio.Lock())
    monkeypatch.setattr(
        sync,
        "execute_rule",
        AsyncMock(
            return_value=RuleExecuteResponse(items=[CrawledArticle(**article(1))])
        ),
    )
    monkeypatch.setattr(sync, "fetch_articles", AsyncMock(return_value=[article(1)]))
    model.ainvoke.return_value = {"results": [result(0, True)]}

    async def run():
        if source_type == "wechat":
            if register:
                return (
                    await sync.register_wechat_source(
                        WechatSourceRequest(fakeid="account-1", nickname="测试公众号")
                    )
                ).sync
            source_id = database.save_wechat_source(
                name="测试公众号", fakeid="account-1"
            )
        else:
            if register:
                return (
                    await sync.register_site(
                        RegisterSiteRequest(
                            site=SiteField(
                                name="测试来源", start_url="https://example.gov.cn/"
                            ),
                            rule=rule,
                        )
                    )
                ).sync
            source_id = site
        return await sync.sync_site(source_id)

    synced = asyncio.run(run())
    assert synced.status == "succeeded"
    assert synced.new == 1
    assert database.list_notifications(project_application_only=True)[1] == 1


def test_empty_crawl_does_not_call_model(site, model):
    assert asyncio.run(classification.classify_and_save_notifications(site, [])) == {
        "found": 0,
        "new": 0,
    }
    model.ainvoke.assert_not_awaited()
