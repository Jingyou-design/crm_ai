from datetime import datetime, timezone
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app.main import app
from app.policy.api import review_router
from app.policy.api.schema import ReviewBatchField


def test_review_batches(monkeypatch):
    batch = ReviewBatchField(
        id=7,
        submitted_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        total=3,
        pending=2,
        approved=1,
    )
    mocked = Mock(return_value=[batch])
    monkeypatch.setattr(review_router, "list_review_batches", mocked)

    response = TestClient(app).get("/review-batches")

    assert response.status_code == 200
    assert response.json()[0]["id"] == 7
    assert response.json()[0]["pending"] == 2
    mocked.assert_called_once_with(None)


def test_submit_review(monkeypatch):
    mocked = Mock()
    monkeypatch.setattr(review_router, "submit_review_batch", mocked)

    response = TestClient(app).post(
        "/notifications/submit-review",
        json={"notification_ids": [1, 2], "confirmed_resubmissions": [3]},
    )

    assert response.status_code == 200
    assert response.json() is True
    request = mocked.call_args.args[0]
    assert request.notification_ids == [1, 2]
    assert request.confirmed_resubmissions == [3]


def test_approve_review(monkeypatch):
    mocked = Mock()
    monkeypatch.setattr(review_router, "approve_review_batch", mocked)

    response = TestClient(app).post(
        "/notifications/approve",
        json={"batch_id": 7, "notification_ids": [4, 5]},
    )

    assert response.status_code == 200
    assert response.json() is True
    mocked.assert_called_once_with(7, [4, 5])
