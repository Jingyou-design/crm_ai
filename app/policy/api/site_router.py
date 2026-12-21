"""来源筛选需要的只读站点列表接口。"""

from fastapi import APIRouter

from app.policy.api.schema import SiteSummary
from app.policy.workflow.sync import list_sites

router = APIRouter()


@router.get(
    "/sites",
    summary="获取来源列表",
    response_model=list[SiteSummary],
)
async def sites() -> list[SiteSummary]:
    return await list_sites()
