"""审批发布需要的审核接口（沿用原 policy 服务的语义）。"""

from datetime import date

from fastapi import APIRouter, Query

from app.policy.api.schema import (
    NotificationApproveRequest,
    NotificationReviewRequest,
    ReviewBatchField,
)
from app.policy.workflow.sync import (
    approve_review_batch,
    list_review_batches,
    submit_review_batch,
)

router = APIRouter()


@router.get(
    "/review-batches",
    summary="获取审核批次列表",
    response_model=list[ReviewBatchField],
)
def review_batches(day: date | None = Query(default=None)) -> list[ReviewBatchField]:
    return list_review_batches(day)


@router.post(
    "/notifications/submit-review",
    summary="打包提交通知审核",
    response_model=bool,
)
def submit_review(request: NotificationReviewRequest) -> bool:
    submit_review_batch(request)
    return True


@router.post(
    "/notifications/approve",
    summary="确认通知审核通过",
    response_model=bool,
)
def approve_review(request: NotificationApproveRequest) -> bool:
    approve_review_batch(request.batch_id, request.notification_ids)
    return True
