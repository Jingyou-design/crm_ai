"""生成稿件、稿件工作台和新闻发布接口。"""

from fastapi import APIRouter, HTTPException, Query, Response

from app.policy.api.schema import (
    GenerationDraftField,
    GenerationDraftPatch,
    GenerationItemField,
    GenerationTaskRequest,
    WorkbenchNewsPage,
    WorkbenchNewsPublish,
    WorkbenchNewsReceipt,
)
from app.policy.workflow import generation

router = APIRouter()


@router.post(
    "/generation-tasks",
    summary="创建生成任务",
    response_model=int,
    status_code=201,
)
def create_generation_task(request: GenerationTaskRequest) -> int:
    return generation.enqueue(request)


@router.get(
    "/generation-tasks/{task_id}/items",
    summary="查看任务进度",
    response_model=list[GenerationItemField],
)
def generation_items(task_id: int) -> list[GenerationItemField]:
    return generation.list_items(task_id)


@router.post(
    "/generation-tasks/{task_id}/retry",
    summary="重试生成失败项",
    status_code=204,
)
def retry_generation_task(task_id: int) -> Response:
    generation.retry(task_id)
    return Response(status_code=204)


@router.get(
    "/generation-items/{item_id}/draft",
    summary="读取生成的稿件",
    response_model=GenerationDraftField,
)
def generation_draft(item_id: int) -> GenerationDraftField:
    draft = generation.get_draft(item_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="稿件尚未生成")
    return draft


@router.put(
    "/generation-items/{item_id}/draft",
    summary="保存稿件编辑",
    status_code=204,
)
def save_generation_draft(item_id: int, request: GenerationDraftPatch) -> Response:
    generation.save_draft(item_id, request)
    return Response(status_code=204)


@router.post(
    "/generation-items/{item_id}/workbench-publication",
    summary="发布网站新闻到工作台",
    response_model=WorkbenchNewsReceipt,
)
def publish_workbench_news(
    item_id: int, request: WorkbenchNewsPublish
) -> WorkbenchNewsReceipt:
    return generation.publish_workbench_news(item_id, request)


@router.get(
    "/workbench-publications",
    summary="读取已发布到工作台的新闻",
    response_model=WorkbenchNewsPage,
)
def workbench_publications(
    before: int | None = Query(default=None, gt=0),
) -> WorkbenchNewsPage:
    return generation.list_workbench_news(before)
