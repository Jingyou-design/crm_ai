import asyncio

from app.policy.api.schema import (
    AutoRegisterSiteRequest,
    ContentGenerateRequest,
    GenerateContentsResponse,
    RegisterSiteRequest,
    RegisterSiteResponse,
    WebsiteAnalyzeRequest,
    WechatSessionRequest,
    WechatSessionResponse,
)
from app.policy.workflow.agent import analyze_website
from app.policy.workflow.ml_news_agent import generate_news_with_agent
from app.policy.workflow.sync import (
    cancel_wechat_login,
    get_wechat_account_status,
    get_wechat_login_state,
    register_site,
    start_wechat_login,
)
from app.policy.workflow.wechat_agent import generate_draft_with_agent


class SiteAnalysisError(ValueError):
    pass


async def generate_contents(
    request: ContentGenerateRequest,
) -> GenerateContentsResponse:
    news, wechat = await asyncio.gather(
        generate_news_with_agent(request, queued=True),
        generate_draft_with_agent(request, queued=True),
    )
    return GenerateContentsResponse(news=news, wechat=wechat)


async def auto_register_site(request: AutoRegisterSiteRequest) -> RegisterSiteResponse:
    analysis = await analyze_website(
        WebsiteAnalyzeRequest(url=request.url, rule_direction=request.rule_direction)
    )
    if not analysis.valid or analysis.rule is None:
        raise SiteAnalysisError(analysis.error or "未生成有效的抓取规则")
    return await register_site(
        RegisterSiteRequest(
            site=analysis.site, rule=analysis.rule, max_pages=request.max_pages
        )
    )


async def wechat_session(request: WechatSessionRequest) -> WechatSessionResponse:
    if request.action == "start":
        login = await start_wechat_login()
    elif request.action == "cancel":
        login = await cancel_wechat_login()
    else:
        login = get_wechat_login_state()
    return WechatSessionResponse(login=login, account=get_wechat_account_status())
