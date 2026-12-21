from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.main import app
from app.policy.api import site_router
from app.policy.api.schema import SiteSummary, SyncResult


def test_sites(monkeypatch):
    mocked = AsyncMock(
        return_value=[
            SiteSummary(
                id=3,
                name="测试来源",
                start_url="https://example.gov.cn/",
                enabled=True,
                configured=True,
                source_type="website",
                source_key="example",
            )
        ]
    )
    monkeypatch.setattr(site_router, "list_sites", mocked)

    response = TestClient(app).get("/sites")

    assert response.status_code == 200
    assert response.json()[0]["name"] == "测试来源"
    mocked.assert_awaited_once_with()


def test_refresh_site(monkeypatch):
    result = SyncResult(site_id=3, status="succeeded", found=2, new=1)
    mocked = AsyncMock(return_value=result)
    monkeypatch.setattr(site_router, "sync_site", mocked)

    response = TestClient(app).post("/sites/3/refresh")

    assert response.status_code == 200
    assert response.json()["site_id"] == 3
    assert response.json()["new"] == 1
    mocked.assert_awaited_once_with(3)


def test_refresh_all(monkeypatch):
    mocked = AsyncMock(
        return_value=[SyncResult(site_id=3, status="succeeded", found=2, new=1)]
    )
    monkeypatch.setattr(site_router, "sync_all", mocked)

    response = TestClient(app).post("/refresh")

    assert response.status_code == 200
    assert response.json()[0]["site_id"] == 3
    mocked.assert_awaited_once_with()
