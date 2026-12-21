"""手动触发规则抓取的接口。"""

from fastapi import APIRouter

from app.policy.api.schema import SyncResult
from app.policy.workflow.sync import sync_all, sync_site

router = APIRouter()

@router.post(
    "/sites/{site_id}/refresh",
    summary="刷新指定抓取站点",
    response_model=SyncResult,
)
async def refresh_site(site_id: int) -> SyncResult:
    return await sync_site(site_id)


@router.post(
    "/refresh",
    summary="刷新全部抓取站点",
    response_model=list[SyncResult],
)
async def refresh_all() -> list[SyncResult]:
    return await sync_all()

