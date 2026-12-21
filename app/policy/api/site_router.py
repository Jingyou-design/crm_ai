"""来源筛选需要的只读站点列表接口。"""

from fastapi import APIRouter

from app.policy.api.schema import SiteSummary, SyncResult
from app.policy.workflow.sync import list_sites, sync_all, sync_site

router = APIRouter()


@router.get(
    "/sites",
    summary="获取来源列表",
    response_model=list[SiteSummary],
)
async def sites() -> list[SiteSummary]:
    return await list_sites()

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

