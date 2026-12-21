import asyncio
import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from openai import APIError, LengthFinishReasonError
from pydantic import ValidationError

from app.ai_grading.api.router import router as grading_router
from app.analysis.api.router import router as analysis_router
from app.policy.api.client_router import router as policy_router
from app.policy.api.review_router import router as policy_review_router
from app.policy.api.generation_router import router as policy_generation_router
from app.policy.api.site_router import router as policy_site_router
from app.policy.config import settings as policy_settings
from app.policy.database import NotificationReviewConflict, initialize
from app.policy.workflow.generation import run_generation_queue
from app.policy.workflow.sync import (
    scheduler_loop,
    wechat_scheduler_loop,
)

logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize()
    tasks: list[asyncio.Task] = []
    if policy_settings.crawler_scheduler_enabled:
        tasks = [
            asyncio.create_task(scheduler_loop()),
            asyncio.create_task(wechat_scheduler_loop()),
        ]
    tasks.append(asyncio.create_task(run_generation_queue()))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="CRM AI 客户端接口", lifespan=lifespan)
app.include_router(policy_router, tags=["policy"])
app.include_router(policy_review_router, tags=["policy-review"])
app.include_router(policy_generation_router, tags=["policy-generation"])
app.include_router(policy_site_router, tags=["policy-sites"])
app.include_router(analysis_router, tags=["analysis"])
app.include_router(grading_router, tags=["learning"])


def _is_analysis_request(request: Request) -> bool:
    return request.url.path == "/analyze" or request.url.path.startswith("/analyze/")


def _is_learning_grading(request: Request) -> bool:
    return request.url.path == "/learning/grading"


@app.exception_handler(NotificationReviewConflict)
async def review_conflict(_: Request, error: NotificationReviewConflict):
    return JSONResponse(status_code=409, content={"detail": str(error)})


@app.exception_handler(TimeoutError)
async def timeout_error(request: Request, _error: TimeoutError):
    if _is_learning_grading(request):
        return JSONResponse(status_code=504, content={"detail": "AI 批阅超时，请重试"})
    if _is_analysis_request(request):
        return JSONResponse(status_code=504, content={"detail": "企业调研超时，请重试"})
    return JSONResponse(status_code=500, content={"detail": "AI 服务处理失败"})


@app.exception_handler(ValueError)
@app.exception_handler(LengthFinishReasonError)
async def invalid_report(request: Request, error: Exception):
    if isinstance(error, LengthFinishReasonError):
        logger.warning("Report output truncated: %s", error.completion.usage)
    elif isinstance(error, ValidationError):
        issues = error.errors(
            include_input=False, include_context=False, include_url=False
        )
        logger.warning("Report validation failed: %s", issues[:5])
    elif str(error).startswith("报告引用未通过搜索证据校验："):
        logger.warning("%s", error)
    else:
        logger.warning("报告校验失败: %s", type(error).__name__)
    if not _is_analysis_request(request):
        return JSONResponse(status_code=500, content={"detail": "AI 服务处理失败"})
    return JSONResponse(
        status_code=422, content={"detail": "报告未通过格式或引用校验，请重新生成"}
    )


@app.exception_handler(httpx.HTTPError)
@app.exception_handler(APIError)
@app.exception_handler(RuntimeError)
async def provider_error(request: Request, error: Exception):
    logger.warning(
        "AI provider failed: path=%s error=%s status=%s",
        request.url.path,
        type(error).__name__,
        getattr(error, "status_code", None),
    )
    if _is_learning_grading(request):
        return JSONResponse(
            status_code=503, content={"detail": "AI 批阅服务暂时不可用，请稍后重试"}
        )
    if not _is_analysis_request(request):
        return JSONResponse(status_code=500, content={"detail": "AI 服务处理失败"})
    return JSONResponse(
        status_code=503, content={"detail": "模型或豆包搜索服务不可用，请检查配置"}
    )


@app.get("/health")
def health():
    return {"status": "ok"}
