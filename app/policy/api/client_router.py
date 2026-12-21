"""政策中心核心接口。"""

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse

from app.policy.api.schema import (
    AutoRegisterSiteRequest,
    ContentGenerateRequest,
    GenerateContentsResponse,
    RegisterSiteResponse,
    SyncResult,
    WechatAccountSearchRequest,
    WechatAccountSearchResponse,
    WechatDraftSyncRequest,
    WechatDraftSyncResult,
    WechatSessionRequest,
    WechatSessionResponse,
    WechatSourceRequest,
)
from app.policy.tools import wechat_attachments
from app.policy.workflow import client as client_workflow
from app.policy.workflow.sync import (
    register_wechat_source,
    search_wechat_sources,
    sync_all,
    sync_site,
)
from app.policy.workflow.wechat import sync_wechat_draft

router = APIRouter()


@router.post(
    "/contents/generate",
    summary="同时生成网站新闻和公众号草稿",
    response_model=GenerateContentsResponse,
)
async def generate_contents(
    request: ContentGenerateRequest,
) -> GenerateContentsResponse:
    return await client_workflow.generate_contents(request)


@router.post(
    "/wechat/drafts/sync",
    summary="同步草稿到微信公众号",
    response_model=WechatDraftSyncResult,
)
async def sync_wechat_draft_client(
    request: WechatDraftSyncRequest,
) -> WechatDraftSyncResult:
    return await sync_wechat_draft(request)


@router.post(
    "/sites/auto-register",
    summary="分析网站并直接注册抓取站点",
    response_model=RegisterSiteResponse,
)
async def auto_register_site(
    request: AutoRegisterSiteRequest,
) -> RegisterSiteResponse:
    try:
        return await client_workflow.auto_register_site(request)
    except client_workflow.SiteAnalysisError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post(
    "/wechat/session",
    summary="微信公众号登录会话（启动/轮询/取消）",
    response_model=WechatSessionResponse,
)
async def wechat_session(
    request: WechatSessionRequest,
) -> WechatSessionResponse:
    return await client_workflow.wechat_session(request)


@router.post(
    "/wechat/sources/search",
    summary="搜索微信公众号",
    response_model=WechatAccountSearchResponse,
)
async def search_wechat(
    request: WechatAccountSearchRequest,
) -> WechatAccountSearchResponse:
    return await search_wechat_sources(request)


@router.post(
    "/wechat/sources",
    summary="添加微信公众号来源",
    response_model=RegisterSiteResponse,
)
async def add_wechat_source(
    request: WechatSourceRequest,
) -> RegisterSiteResponse:
    return await register_wechat_source(request)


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


@router.get("/attachments/{archive_key}", summary="附件预览页")
def get_attachment_page(archive_key: str) -> HTMLResponse:
    try:
        return HTMLResponse(wechat_attachments.render_attachment_page(archive_key))
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get("/attachments/{archive_key}/qrcode.png", summary="附件二维码")
def get_attachment_qr(archive_key: str) -> Response:
    try:
        return Response(
            wechat_attachments.render_attachment_qr(archive_key), media_type="image/png"
        )
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get("/attachments/{archive_key}/{file_token}", summary="下载附件文件")
def get_attachment_file(archive_key: str, file_token: str) -> FileResponse:
    try:
        path, name, content_type = wechat_attachments.attachment_file(
            archive_key, file_token
        )
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return FileResponse(path, filename=name, media_type=content_type)
