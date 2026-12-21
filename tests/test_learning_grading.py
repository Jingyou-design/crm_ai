import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.ai_grading.api import router as learning_router
from app.ai_grading.api.schema import (
    LearningGradingDecision,
    LearningGradingRequest,
    LearningGradingResult,
)
from app.ai_grading.workflow import grading
from app.main import app


class FakeModel:
    def __init__(self, result):
        self.result = result

    async def ainvoke(self, _messages):
        return self.result


def grading_request() -> LearningGradingRequest:
    return LearningGradingRequest(
        questions=[
            {
                "index": 0,
                "title": "请简述成果转化的主要步骤。",
                "type": "问答",
                "score": 10,
                "expected": ["梳理成果", "对接需求", "形成方案"],
                "answers": ["梳理成果并形成方案"],
            },
            {
                "index": 1,
                "title": "填空：浙江省科技型中小企业评价办法是____。",
                "type": "填空",
                "score": 5,
                "expected": ["评价办法"],
                "answers": ["未填写"],
            },
        ]
    )


def test_learning_grading_endpoint(monkeypatch):
    result = LearningGradingResult(
        results=[
            LearningGradingDecision(index=0, score=8, reason="覆盖部分关键点"),
            LearningGradingDecision(index=1, score=0, reason="未填正确内容"),
        ],
        total_score=8,
    )
    mocked = AsyncMock(return_value=result)
    monkeypatch.setattr(learning_router, "grade_learning_answers", mocked)

    response = TestClient(app).post(
        "/learning/grading",
        json=grading_request().model_dump(),
    )

    assert response.status_code == 200
    assert response.json()["total_score"] == 8
    mocked.assert_awaited_once()


def test_crm_review_uses_max_score_and_reads_mark(monkeypatch):
    question = grading_request().questions[0].model_dump()
    question["index"] = 3
    question["max_score"] = question.pop("score")
    decision = {"index": 3, "score": 7.5, "reason": "缺少对接需求"}
    model = FakeModel({"results": [decision]})
    monkeypatch.setattr(grading.LLMCreator, "get_llm", AsyncMock(return_value=model))

    response = TestClient(app).post("/learning/grading", json={"questions": [question]})

    assert response.status_code == 200
    assert response.json() == {
        "results": [{**decision, "mark": 7.5}],
        "total_score": 7.5,
    }


def test_learning_grading_uses_model_and_returns_scores(monkeypatch):
    fake = FakeModel(
        {
            "results": [
                {"index": 0, "score": 7.5, "reason": "部分关键点缺失"},
                {"index": 1, "score": 5, "reason": "回答正确"},
            ]
        }
    )
    monkeypatch.setattr(
        grading.LLMCreator,
        "get_llm",
        AsyncMock(return_value=fake),
    )

    result = asyncio.run(grading.grade_learning_answers(grading_request()))

    assert [item.index for item in result.results] == [0, 1]
    assert [item.score for item in result.results] == [7.5, 5]
    assert result.total_score == 12.5


def test_learning_grading_rejects_mismatched_indexes(monkeypatch):
    fake = FakeModel({"results": [{"index": 99, "score": 1, "reason": "题号错误"}]})
    monkeypatch.setattr(
        grading.LLMCreator,
        "get_llm",
        AsyncMock(return_value=fake),
    )

    with pytest.raises(ValueError, match="题号"):
        asyncio.run(grading.grade_learning_answers(grading_request()))


def test_learning_grading_rejects_score_over_max(monkeypatch):
    fake = FakeModel(
        {
            "results": [
                {"index": 0, "score": 11, "reason": "超分"},
                {"index": 1, "score": 1, "reason": "正常"},
            ]
        }
    )
    monkeypatch.setattr(
        grading.LLMCreator,
        "get_llm",
        AsyncMock(return_value=fake),
    )

    with pytest.raises(ValueError, match="分数超出范围"):
        asyncio.run(grading.grade_learning_answers(grading_request()))


def test_learning_grading_endpoint_returns_422_on_invalid_result(monkeypatch):
    monkeypatch.setattr(
        learning_router,
        "grade_learning_answers",
        AsyncMock(side_effect=ValueError("题号不一致")),
    )

    response = TestClient(app).post(
        "/learning/grading",
        json=grading_request().model_dump(),
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "题号不一致"
