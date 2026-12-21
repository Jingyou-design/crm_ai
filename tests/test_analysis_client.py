from fastapi.testclient import TestClient

from app.main import app


def test_analysis_routes_are_exposed():
    client = TestClient(app)
    assert client.post("/analyze", json={}).status_code == 422
    assert client.post("/analyze/export?format=docx", json={}).status_code == 422
    assert client.post("/analyze/export?format=pdf", json={}).status_code == 422
    assert client.post("/analyze/export?format=bad", json={}).status_code == 422
    assert client.post("/analyze/docx", json={}).status_code == 404
    assert client.post("/analyze/pdf", json={}).status_code == 404
