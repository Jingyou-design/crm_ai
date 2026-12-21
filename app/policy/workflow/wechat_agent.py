import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from deepagents.backends import StateBackend
from deepagents.middleware.subagents import SubAgentMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import ToolErrorMiddleware
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import tool
from lxml import etree
from lxml import html as lxml_html
from pydantic import BaseModel, Field

from app.policy.api.schema import (
    ContentGenerateRequest,
    WechatDraftGenerateResponse,
    WechatRemoteArticle,
    WechatTemplateArticle,
)
from app.policy.config import LLMCreator, LLMs, settings
from app.policy.tools.mineru import handle_mineru_error, parse_document_with_mineru
from app.policy.tools.wechat_attachments import (
    WechatAttachmentArchive,
    archive_wechat_asset,
    create_wechat_attachment_archive,
    render_archive_block,
)
from app.policy.tools.wechat_templates import WechatTemplateType, load_wechat_template
from app.policy.workflow.sandbox_runtime import create_cube_backend
from app.policy.workflow.wechat import collect_draft_html

SKILL_PATH = (
    Path(__file__).parents[1] / "skills" / "government-wechat-publisher" / "SKILL.md"
)


class PublisherAgentResult(BaseModel):
    content_html: str = Field(min_length=1, max_length=100_000)
    digest: str = Field(min_length=1, max_length=120)


class TemplateDecision(BaseModel):
    template_type: WechatTemplateType


@dataclass
class PublisherSession:
    notification_id: int
    item: dict = field(default_factory=dict)
    source_url: str = ""
    raw_html: str = ""
    template: WechatRemoteArticle | None = None
    template_articles: list[WechatTemplateArticle] = field(default_factory=list)
    template_style_guide: str = ""
    attachment_archive: WechatAttachmentArchive | None = None


async def _load_source(session: PublisherSession, *, queued: bool = False) -> None:
    if session.item:
        return
    session.item, session.source_url, session.raw_html = await collect_draft_html(
        session.notification_id, queued=queued
    )


def _template_classifier(session: PublisherSession, model: BaseChatModel) -> dict:
    @tool
    async def load_template_classification_context() -> str:
        """读取待发布通知的标题、栏目和正文，仅用于选择模板。"""
        await _load_source(session)
        return json.dumps(
            {
                "title": session.item["title"],
                "section": session.item["section"],
                "source_url": session.source_url,
                "raw_html": session.raw_html,
            },
            ensure_ascii=False,
        )

    return {
        "name": "template-classifier",
        "description": "读取通知内容，并从四种公众号模板中选择唯一合适的一种。",
        "system_prompt": (
            "你只负责选择公众号模板。必须先调用且只调用一次 "
            "load_template_classification_context，然后返回 TemplateDecision。"
            "申报、征集、报名、项目申请使用 application_notice；普通通知、公告使用 "
            "general_notice；政策说明、政策问答、文件解读使用 policy_explanation；"
            "名单、结果、认定或评审公示使用 list_publication。结合正文实际目的判断，"
            "不要只看栏目名称。"
        ),
        "model": model,
        "tools": [load_template_classification_context],
        "response_format": ToolStrategy(TemplateDecision),
    }


def _publisher_tools(session: PublisherSession, backend=None):
    @tool
    async def load_publication_context(template_type: WechatTemplateType) -> list[dict]:
        """按模板识别子智能体给出的类型，读取对应只读模板。"""
        await _load_source(session)
        if session.template is None:
            (
                session.template,
                session.template_articles,
                session.template_style_guide,
            ) = load_wechat_template(
                template_type,
            )
        if session.template is None:
            raise ValueError("公众号模板尚未加载")
        context = {
            "template_style_guide": session.template_style_guide,
            "fixed_company_article": {
                "attached_by_program": True,
                "titles": [article.title for article in session.template_articles],
            },
        }
        return [{"type": "text", "text": json.dumps(context, ensure_ascii=False)}]

    tools = [load_publication_context, parse_document_with_mineru]
    if backend is not None and session.attachment_archive is not None:

        @tool
        async def archive_wechat_asset_tool(asset_url: str, name: str) -> dict:
            """下载公众号附件、正文附件图片或二维码指向的文件，并返回统一附件页。"""
            try:
                return await archive_wechat_asset(
                    backend, session.attachment_archive, asset_url, name
                )
            except ValueError as error:
                return {"files": [], "error": str(error)}

        tools.append(archive_wechat_asset_tool)
    return tools


def _looks_like_source_block(element) -> bool:
    if not isinstance(element.tag, str):
        return False
    text = "".join(element.text_content().split())
    if not text or len(text) > 120:
        return False
    return text.lstrip("【[（(｜|·、-—").startswith(("信息来源", "来源"))


def _strip_source_attribution(content_html: str) -> str:
    """删除模型自觉加上的“信息来源”落款区块，取最深层匹配块。"""
    document = lxml_html.fragment_fromstring(content_html, create_parent="div")
    candidates = [el for el in document.iter() if _looks_like_source_block(el)]
    if not candidates:
        return content_html
    deepest = max(candidates, key=lambda el: len(el.getroottree().getpath(el)))
    parent = deepest.getparent()
    if parent is None:
        return content_html
    parent.remove(deepest)
    return "".join(etree.tostring(child, encoding="unicode") for child in document)


_CHAPTER_MARKER = re.compile(r"(?:[一二三四五六七八九十]{1,3}、|\d{1,2}[.、])")
_FLEX_DISPLAY = re.compile(r"(?i)(?<![-\w])display\s*:\s*(?:inline-)?flex\b")


def _repair_draft_layout(content_html: str) -> str:
    """防止未闭合的模板 flex 容器把多个章节横向排成窄列。"""
    document = lxml_html.fragment_fromstring(content_html, create_parent="div")
    changed = False
    for element in document.iter():
        style = element.get("style", "") if isinstance(element.tag, str) else ""
        if not _FLEX_DISPLAY.search(style):
            continue
        markers = set(_CHAPTER_MARKER.findall("".join(element.text_content().split())))
        if len(markers) < 2:
            continue
        element.set("style", _FLEX_DISPLAY.sub("display:block", style))
        changed = True
    if not changed:
        return content_html
    return "".join(etree.tostring(child, encoding="unicode") for child in document)


def _finalize_draft(
    session: PublisherSession, result: PublisherAgentResult
) -> WechatDraftGenerateResponse:
    if not session.item or session.template is None:
        raise ValueError("Publisher Agent 未读取发布上下文")
    content_html = _repair_draft_layout(result.content_html)
    if session.item.get("source_type") == "wechat":
        content_html = _strip_source_attribution(content_html)
        if session.attachment_archive is not None:
            content_html += render_archive_block(session.attachment_archive)
    return WechatDraftGenerateResponse(
        notification_id=session.notification_id,
        title=session.item["title"].strip()[:64],
        author=settings.wechat_default_author[:16],
        digest=result.digest.strip()[:120],
        content_html=content_html,
        thumb_media_id=session.template.thumb_media_id,
        cover_url=session.template.thumb_url,
        template_articles=session.template_articles,
    )


async def generate_draft_with_agent(
    request: ContentGenerateRequest, *, queued: bool = False
) -> WechatDraftGenerateResponse:
    session = PublisherSession(notification_id=request.notification_id)
    await _load_source(session, queued=queued)
    model = await LLMCreator.get_llm(LLMs.FLASH, retry=False)

    async def run(backend=None) -> PublisherAgentResult:
        agent = create_agent(
            model=model,
            tools=_publisher_tools(session, backend),
            middleware=[
                SubAgentMiddleware(
                    backend=StateBackend(),
                    subagents=[_template_classifier(session, model)],
                    system_prompt=(
                        "必须先使用 task 调用 template-classifier 选择模板；收到它返回的 "
                        "template_type 后，再把该值传给 load_publication_context。"
                    ),
                    task_description="委派模板类型识别任务。",
                ),
                ToolErrorMiddleware(
                    on_error=handle_mineru_error,
                    tools=[parse_document_with_mineru],
                ),
            ],
            system_prompt=SKILL_PATH.read_text(encoding="utf-8"),
            response_format=ToolStrategy(PublisherAgentResult),
            name="government-wechat-publisher",
        )
        state = await agent.ainvoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "请根据以下网页原始数据生成公众号编辑结果。先委派模板识别，"
                            "再读取对应模板，最后自行分析 HTML，并按需使用 MinerU 读取"
                            "正文中的附件或文字图片；公众号附件、附件图片和功能二维码"
                            "必须调用 archive_wechat_asset_tool 归档：\n"
                            + json.dumps(
                                {
                                    "title": session.item["title"],
                                    "site_name": session.item["site_name"],
                                    "source_type": session.item["source_type"],
                                    "url": session.source_url,
                                    "raw_html": session.raw_html,
                                },
                                ensure_ascii=False,
                            )
                        ),
                    }
                ]
            }
        )
        return PublisherAgentResult.model_validate(state["structured_response"])

    if session.item.get("source_type") == "wechat":
        session.attachment_archive = create_wechat_attachment_archive(
            session.notification_id, session.item["title"], session.source_url
        )
        async with create_cube_backend(f"wechat-publisher-{uuid4().hex}") as backend:
            result = await run(backend)
    else:
        result = await run()
    return _finalize_draft(session, result)


__all__ = ["generate_draft_with_agent"]
