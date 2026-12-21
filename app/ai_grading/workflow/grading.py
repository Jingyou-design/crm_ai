import asyncio
import json

from app.ai_grading.api.schema import (
    LearningGradingModelResult,
    LearningGradingRequest,
    LearningGradingResult,
)
from app.ai_grading.prompt.grading import LEARNING_GRADING_PROMPT
from app.policy.config import LLMCreator, LLMs


async def grade_learning_answers(
    request: LearningGradingRequest,
) -> LearningGradingResult:
    """调用模型结合提示词给出每道题的评分建议。"""
    async with asyncio.timeout(45):
        model = await LLMCreator.get_llm(
            LLMs.FLASH,
            schema=LearningGradingModelResult,
            retry=False,
        )
        result = LearningGradingModelResult.model_validate(
            await model.ainvoke(
                [
                    ("system", LEARNING_GRADING_PROMPT),
                    ("human", json.dumps(request.model_dump(), ensure_ascii=False)),
                ]
            )
        )

    expected_indexes = sorted(question.index for question in request.questions)
    if sorted(item.index for item in result.results) != expected_indexes:
        raise ValueError("AI 阅卷结果的题号与请求不一致")

    by_index = {question.index: question for question in request.questions}
    order = {
        question.index: position for position, question in enumerate(request.questions)
    }
    for item in result.results:
        question = by_index[item.index]
        if item.score < 0 or item.score > question.score:
            raise ValueError(f"AI 阅卷结果第 {item.index} 题分数超出范围")

    decisions = sorted(result.results, key=lambda item: order[item.index])
    return LearningGradingResult(
        results=decisions,
        total_score=sum(item.score for item in decisions),
    )
