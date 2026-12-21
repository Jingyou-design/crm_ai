"""学习中心 AI 接口。"""

from fastapi import APIRouter, HTTPException

from app.ai_grading.api.schema import LearningGradingRequest, LearningGradingResult
from app.ai_grading.workflow.grading import grade_learning_answers

router = APIRouter()


@router.post(
    "/learning/grading",
    summary="试卷批阅评分",
    response_model=LearningGradingResult,
)
async def learning_grading(
    request: LearningGradingRequest,
) -> LearningGradingResult:
    try:
        return await grade_learning_answers(request)
    except TimeoutError as error:
        raise HTTPException(status_code=504, detail="AI 批阅超时，请重试") from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
