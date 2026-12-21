import json
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.main import app
from app.policy.api import client_router
from app.policy.api.schema import (
    NewsGenerateResponse,
    RegisterSiteResponse,
    SiteSummary,
    SyncResult,
    WebsiteAnalyzeResponse,
    WechatAccountSearchResponse,
    WechatAccountStatus,
    WechatDraftGenerateResponse,
    WechatDraftSyncResult,
    WechatLoginState,
)
from app.policy.config import settings
from app.policy.workflow import client as client_workflow

RULE = {
    "allowed_hosts": ["example.gov.cn"],
    "sections": [
        {
            "name": "公告",
            "request": {"url": "https://example.gov.cn/list"},
            "response_type": "html",
            "items": {"selector_type": "xpath", "selector": "//li"},
            "fields": {
                "title": {"selector": "./a"},
                "url": {"selector": "./a", "attribute": "href"},
            },
        }
    ],
}


def register_response(name: str = "测试站点") -> RegisterSiteResponse:
    return RegisterSiteResponse(
        site=SiteSummary(
            id=1,
            name=name,
            start_url="https://example.gov.cn/",
            enabled=True,
            configured=True,
        ),
        sync=SyncResult(site_id=1, status="succeeded", found=1, new=1),
    )


def test_health():
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_generate_contents_returns_news_and_wechat(monkeypatch):
    news = NewsGenerateResponse(
        notification_id=7,
        title="网站新闻",
        content_html="<h1>新闻</h1>",
    )
    wechat = WechatDraftGenerateResponse(
        notification_id=7,
        title="公众号草稿",
        content_html="<p>公众号</p>",
    )
    news_agent = AsyncMock(return_value=news)
    wechat_agent = AsyncMock(return_value=wechat)
    monkeypatch.setattr(client_workflow, "generate_news_with_agent", news_agent)
    monkeypatch.setattr(client_workflow, "generate_draft_with_agent", wechat_agent)

    response = TestClient(app).post("/contents/generate", json={"notification_id": 7})

    assert response.status_code == 200
    body = response.json()
    assert body["news"]["content_html"] == "<h1>新闻</h1>"
    assert body["wechat"]["content_html"] == "<p>公众号</p>"
    assert news_agent.await_args.kwargs == {"queued": True}
    assert wechat_agent.await_args.kwargs == {"queued": True}


def test_auto_register_success(monkeypatch):
    analysis = WebsiteAnalyzeResponse.model_validate(
        {
            "valid": True,
            "site": {"name": "测试站点", "start_url": "https://example.gov.cn/"},
            "rule": RULE,
        }
    )
    analyze = AsyncMock(return_value=analysis)
    register = AsyncMock(return_value=register_response())
    monkeypatch.setattr(client_workflow, "analyze_website", analyze)
    monkeypatch.setattr(client_workflow, "register_site", register)

    response = TestClient(app).post(
        "/sites/auto-register",
        json={"url": "https://example.gov.cn/", "rule_direction": "只抓公告"},
    )

    assert response.status_code == 200
    assert response.json()["site"]["name"] == "测试站点"
    analyze.assert_awaited_once()
    register.assert_awaited_once()


def test_auto_register_does_not_register_invalid_analysis(monkeypatch):
    analysis = WebsiteAnalyzeResponse.model_validate(
        {
            "valid": False,
            "site": {"start_url": "https://example.gov.cn/"},
            "error": "规则未通过验证",
        }
    )
    monkeypatch.setattr(
        client_workflow, "analyze_website", AsyncMock(return_value=analysis)
    )
    register = AsyncMock()
    monkeypatch.setattr(client_workflow, "register_site", register)

    response = TestClient(app).post(
        "/sites/auto-register",
        json={"url": "https://example.gov.cn/", "rule_direction": "只抓公告"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "规则未通过验证"
    register.assert_not_awaited()


def test_wechat_session_status_returns_login_and_account(monkeypatch):
    login = WechatLoginState(status="scanning", qrcode_url="https://example.com/qr")
    account = WechatAccountStatus(logged_in=False)
    monkeypatch.setattr(client_workflow, "get_wechat_login_state", lambda: login)
    monkeypatch.setattr(client_workflow, "get_wechat_account_status", lambda: account)

    response = TestClient(app).post("/wechat/session", json={"action": "status"})

    assert response.status_code == 200
    assert response.json()["login"]["status"] == "scanning"
    assert response.json()["account"]["logged_in"] is False


def test_wechat_session_start_and_cancel(monkeypatch):
    login = WechatLoginState(status="scanning")
    account = WechatAccountStatus(logged_in=False)
    start = AsyncMock(return_value=login)
    cancel = AsyncMock(return_value=login)
    monkeypatch.setattr(client_workflow, "start_wechat_login", start)
    monkeypatch.setattr(client_workflow, "cancel_wechat_login", cancel)
    monkeypatch.setattr(client_workflow, "get_wechat_account_status", lambda: account)

    assert (
        TestClient(app).post("/wechat/session", json={"action": "start"}).status_code
        == 200
    )
    start.assert_awaited_once()
    assert (
        TestClient(app).post("/wechat/session", json={"action": "cancel"}).status_code
        == 200
    )
    cancel.assert_awaited_once()


def test_wechat_source_search_and_add(monkeypatch):
    search = AsyncMock(return_value=WechatAccountSearchResponse(results=[], total=0))
    add = AsyncMock(return_value=register_response("测试公众号"))
    monkeypatch.setattr(client_router, "search_wechat_sources", search)
    monkeypatch.setattr(client_router, "register_wechat_source", add)

    search_response = TestClient(app).post(
        "/wechat/sources/search", json={"keyword": "测试"}
    )
    assert search_response.status_code == 200
    search.assert_awaited_once()

    add_response = TestClient(app).post(
        "/wechat/sources",
        json={"fakeid": "wx123", "nickname": "测试公众号", "bookId": "book"},
    )
    assert add_response.status_code == 200
    add.assert_awaited_once()


def test_wechat_draft_sync(monkeypatch):
    sync = AsyncMock(
        return_value=WechatDraftSyncResult(media_id="media-1", article_count=1)
    )
    monkeypatch.setattr(client_router, "sync_wechat_draft", sync)

    response = TestClient(app).post(
        "/wechat/drafts/sync",
        json={"articles": [{"title": "标题", "content_html": "<p>正文</p>"}]},
    )

    assert response.status_code == 200
    assert response.json() == {"media_id": "media-1", "article_count": 1}
    sync.assert_awaited_once()


def test_attachment_routes(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "attachment_storage_path", str(tmp_path))
    monkeypatch.setattr(settings, "attachment_public_base_url", "http://test")
    archive = tmp_path / "testarchive"
    archive.mkdir()
    token = "0123456789abcdef"
    content = b"attachment-content"
    (archive / token).write_bytes(content)
    (archive / "manifest.json").write_text(
        json.dumps(
            {
                "article_id": 1,
                "title": "测试附件",
                "source_url": "https://example.com",
                "created_at": "2026-01-01T00:00:00+00:00",
                "files": [
                    {
                        "token": token,
                        "name": "测试.txt",
                        "content_type": "text/plain",
                        "size": len(content),
                        "source_url": "https://example.com",
                        "download_url": "http://test/attachments/testarchive/" + token,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    client = TestClient(app)

    page = client.get("/attachments/testarchive")
    assert page.status_code == 200
    assert "测试附件" in page.text

    qr = client.get("/attachments/testarchive/qrcode.png")
    assert qr.status_code == 200
    assert qr.headers["content-type"] == "image/png"

    file_response = client.get("/attachments/testarchive/" + token)
    assert file_response.status_code == 200
    assert file_response.content == content


def test_attachment_routes_are_documented():
    paths = app.openapi()["paths"]
    assert "/attachments/{archive_key}" in paths
    assert "/attachments/{archive_key}/qrcode.png" in paths
    assert "/attachments/{archive_key}/{file_token}" in paths


def test_policy_center_core_interface_set():
    paths = app.openapi()["paths"]
    policy_paths = {
        path
        for path in paths
        if path not in {"/analyze", "/analyze/export", "/health"}
    }
    assert policy_paths == {
        "/sites/auto-register",
        "/wechat/session",
        "/wechat/sources/search",
        "/wechat/sources",
        "/refresh",
        "/contents/generate",
        "/attachments/{archive_key}",
        "/attachments/{archive_key}/qrcode.png",
        "/attachments/{archive_key}/{file_token}",
        "/wechat/drafts/sync",
    }


def test_removed_interfaces_are_not_exposed():
    client = TestClient(app)
    paths = app.openapi()["paths"]
    removed_paths = [
        "/notifications",
        "/sites",
        "/sites/{site_id}/refresh",
        "/review-batches",
        "/notifications/submit-review",
        "/notifications/approve",
        "/generation-tasks",
        "/generation-tasks/{task_id}/items",
        "/generation-tasks/{task_id}/retry",
        "/generation-items/{item_id}/draft",
        "/generation-items/{item_id}/workbench-publication",
        "/workbench-publications",
        "/learning/grading",
    ]
    for path in removed_paths:
        assert path not in paths
    assert client.get("/notifications").status_code == 404
    assert client.get("/sites").status_code == 404
    assert client.post("/sites/3/refresh").status_code == 404
    assert client.get("/review-batches").status_code == 404
    assert client.get("/workbench-publications").status_code == 404
    assert client.post("/learning/grading", json={"questions": []}).status_code == 404

def test_refresh_site(monkeypatch):
    mocked = AsyncMock(
        return_value=SyncResult(site_id=3, status="succeeded", found=2, new=1)
    )
    monkeypatch.setattr(client_router, "sync_site", mocked)

    response = TestClient(app).post("/refresh", params={"site_id": 3})

    assert response.status_code == 200
    assert response.json()[0]["site_id"] == 3
    assert response.json()[0]["new"] == 1
    mocked.assert_awaited_once_with(3)


def test_refresh_all(monkeypatch):
    mocked = AsyncMock(
        return_value=[SyncResult(site_id=3, status="succeeded", found=2, new=1)]
    )
    monkeypatch.setattr(client_router, "sync_all", mocked)

    response = TestClient(app).post("/refresh")

    assert response.status_code == 200
    assert response.json()[0]["site_id"] == 3
    mocked.assert_awaited_once_with()

