from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.main import app
from app.policy.api import site_router
from app.policy.api.schema import SiteSummary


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
