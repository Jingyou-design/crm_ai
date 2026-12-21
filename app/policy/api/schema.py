import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator


class WebsiteAnalyzeRequest(BaseModel):
    url: str = Field(..., min_length=1)
    rule_direction: str = Field(..., min_length=1, max_length=500)


class AutoRegisterSiteRequest(WebsiteAnalyzeRequest):
    max_pages: int = Field(default=1, ge=1, le=10)


class SiteField(BaseModel):
    name: str = ""
    start_url: str


class RequestField(BaseModel):
    method: Literal["GET", "POST"] = "GET"
    url: str
    params: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    body: dict[str, str] = Field(default_factory=dict)


class ItemSelectorField(BaseModel):
    selector_type: Literal["xpath", "css", "json_path"]
    selector: str = Field(
        ...,
        min_length=1,
        description="json_path 使用简化点分路径，如 $.rows；不支持 [*] 等 JSONPath 表达式",
    )


class ValueSelectorField(BaseModel):
    selector: str = Field(..., min_length=1)
    attribute: str = "text"
    template: str | None = None


class ArticleFieldsField(BaseModel):
    title: ValueSelectorField
    url: ValueSelectorField
    date: ValueSelectorField | None = None


class PaginationField(BaseModel):
    parameter: str = Field(..., min_length=1)
    location: Literal["params", "body"] | None = Field(
        default=None,
        description="分页参数位置：params 为 URL 查询参数，body 为 POST 表单；省略时沿用参数在 body 中的位置，否则使用 params",
    )
    encoding: Literal["number", "json_string"] = "number"
    start: int = Field(default=1, ge=0)
    page_field: str = "pageNo"
    page_size_field: str = "pageSize"
    page_size: int = Field(default=15, ge=1, le=100)


class SectionRuleField(BaseModel):
    name: str = Field(..., min_length=1)
    request: RequestField
    response_type: Literal["html", "json"]
    content_path: str | None = None
    items: ItemSelectorField
    fields: ArticleFieldsField
    pagination: PaginationField | None = None


class CrawlerRuleField(BaseModel):
    engine: Literal["declarative"] = "declarative"
    allowed_hosts: list[str] = Field(min_length=1)
    initial_requests: list[RequestField] = Field(default_factory=list)
    sections: list[SectionRuleField] = Field(min_length=1)


class CrawledArticle(BaseModel):
    section: str
    title: str
    url: str
    date: str | None = None


class WebsiteAnalyzeResponse(BaseModel):
    valid: bool
    site: SiteField
    rule: CrawlerRuleField | None = None
    preview: list[CrawledArticle] = Field(default_factory=list, max_length=5)
    error: str | None = None


class RuleExecuteRequest(BaseModel):
    rule: CrawlerRuleField
    max_pages: int = Field(default=1, ge=1, le=10)


class RuleExecuteResponse(BaseModel):
    items: list[CrawledArticle] = Field(default_factory=list)


class RegisterSiteRequest(BaseModel):
    site: SiteField
    rule: CrawlerRuleField
    max_pages: int = Field(default=1, ge=1, le=10)


class SyncResult(BaseModel):
    site_id: int
    status: Literal["succeeded", "failed"]
    found: int = 0
    new: int = 0
    error: str | None = None


class WechatSourceRequest(BaseModel):
    fakeid: str = Field(..., min_length=1)
    nickname: str = Field(..., min_length=1)
    book_id: str = Field(default="", alias="bookId")


class WechatAccountField(WechatSourceRequest):
    alias: str = ""
    round_head_img: str = ""
    signature: str = ""


class WechatAccountSearchRequest(BaseModel):
    keyword: str = Field(..., min_length=1, max_length=200)


class WechatAccountSearchResponse(BaseModel):
    results: list[WechatAccountField] = Field(default_factory=list)
    total: int = 0


class WechatLoginState(BaseModel):
    status: Literal["idle", "scanning", "scanned", "success", "failed", "expired"] = (
        "idle"
    )
    message: str = ""
    qrcode_url: str = ""
    nickname: str = ""


class WechatAccountStatus(BaseModel):
    logged_in: bool = False
    message: str = ""
    nickname: str = ""


class WechatSessionRequest(BaseModel):
    action: Literal["start", "status", "cancel"] = "status"


class WechatSessionResponse(BaseModel):
    login: WechatLoginState
    account: WechatAccountStatus


class SiteSummary(BaseModel):
    id: int
    name: str
    start_url: str
    enabled: bool
    configured: bool
    sections: list[str] = Field(default_factory=list)
    notification_count: int = 0
    last_crawled_at: str | None = None
    last_error: str | None = None
    source_type: Literal["website", "wechat"] = "website"
    source_key: str | None = None


class RegisterSiteResponse(BaseModel):
    site: SiteSummary
    sync: SyncResult


class SiteEnabledRequest(BaseModel):
    enabled: bool


ReviewStatus = Literal["unsubmitted", "pending", "approved"]


class NotificationReviewRequest(BaseModel):
    notification_ids: list[Annotated[int, Field(gt=0)]] = Field(
        min_length=1, max_length=200
    )
    confirmed_resubmissions: list[Annotated[int, Field(gt=0)]] = Field(
        default_factory=list, max_length=200
    )


class NotificationApproveRequest(BaseModel):
    batch_id: int = Field(gt=0)
    notification_ids: list[Annotated[int, Field(gt=0)]] = Field(max_length=200)


class ReviewBatchField(BaseModel):
    id: int
    submitted_at: datetime | None
    total: int
    pending: int
    approved: int


class NotificationQuery(BaseModel):
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0)
    site_id: int | None = None
    source_type: Literal["website", "wechat"] | None = None
    section: str | None = None
    days: int | None = Field(default=None, ge=1, le=3650)
    q: str | None = Field(default=None, max_length=100)
    unread_only: bool = False
    project_application_only: bool | None = None
    review_status: ReviewStatus | None = None
    review_batch_id: int | None = Field(default=None, gt=0)


class NotificationField(BaseModel):
    id: int
    site_id: int
    site_name: str
    source_type: Literal["website", "wechat"] = "website"
    section: str
    title: str
    url: str
    published_at: str | None = None
    discovered_at: str
    read_at: str | None = None
    is_project_application: bool = False
    review_status: ReviewStatus = "unsubmitted"


class NotificationPage(BaseModel):
    items: list[NotificationField]
    total: int


class ContentGenerateRequest(BaseModel):
    notification_id: int = Field(gt=0)


class WechatTemplateArticle(BaseModel):
    title: str = ""
    author: str = ""
    digest: str = ""
    content_html: str = ""
    content_source_url: str = ""
    thumb_media_id: str = ""
    thumb_url: str = ""
    template_locked: bool = True


class ContentGenerateResponse(BaseModel):
    notification_id: int
    title: str = Field(min_length=1, max_length=64)
    digest: str = Field(default="", max_length=120)


class NewsGenerateResponse(ContentGenerateResponse):
    content_html: str = Field(min_length=1, max_length=100_000)

    @field_validator("content_html", mode="before")
    @classmethod
    def normalize_html(cls, value):
        if not isinstance(value, str):
            return value
        text = value.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        if re.search(r"<\s*(script|style|iframe|object|embed)\b", text, re.I):
            raise ValueError("新闻正文不得包含脚本或样式标签")
        if not re.search(
            r"<(p|h[1-6]|ul|ol|table|div|blockquote|section|article|strong|em|a|img|br)\b",
            text,
            re.I,
        ):
            raise ValueError("新闻正文必须返回 HTML 富文本")
        return text


class LegacyNewsGenerateResponse(ContentGenerateResponse):
    content_markdown: str = Field(min_length=1, max_length=100_000)


class WechatDraftGenerateResponse(ContentGenerateResponse):
    content_html: str = Field(min_length=1, max_length=100_000)
    author: str = Field(default="", max_length=16)
    thumb_media_id: str = ""
    cover_url: str = ""
    template_articles: list[WechatTemplateArticle] = Field(default_factory=list)


class GenerateContentsResponse(BaseModel):
    news: NewsGenerateResponse
    wechat: WechatDraftGenerateResponse


GenerationChannel = Literal["news", "wechat"]
GenerationStatus = Literal["queued", "running", "done", "failed"]


class GenerationSelection(BaseModel):
    notification_id: int = Field(gt=0)
    channel: GenerationChannel


class GenerationTaskRequest(BaseModel):
    items: list[GenerationSelection] = Field(min_length=1, max_length=400)


class GenerationTaskField(BaseModel):
    id: int
    created_at: datetime
    total: int
    queued: int
    running: int
    done: int
    failed: int


class GenerationItemField(BaseModel):
    id: int
    title: str
    channel: GenerationChannel
    status: GenerationStatus
    media_id: str | None = None
    sync_pending: bool = False


class GenerationDraftPatch(BaseModel):
    title: str = Field(min_length=1, max_length=64)
    body: str = Field(min_length=1, max_length=100_000)
    media_id: str | None = Field(default=None, max_length=256)


class GenerationDraftField(GenerationDraftPatch):
    id: int
    channel: GenerationChannel
    source_url: str
    published_at: datetime | None = None
    sync_pending: bool = False
    article: NewsGenerateResponse | LegacyNewsGenerateResponse | WechatDraftGenerateResponse


class WorkbenchNewsPublish(BaseModel):
    title: str = Field(min_length=1, max_length=64)
    body: str = Field(min_length=1, max_length=100_000)

    @field_validator("title", "body")
    @classmethod
    def non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("新闻标题和正文不能为空")
        return value


class WorkbenchNewsReceipt(BaseModel):
    published_at: datetime


class WorkbenchNewsItem(WorkbenchNewsReceipt):
    id: int
    title: str
    body: str
    source_url: str | None = None
    source_name: str | None = None


class WorkbenchNewsPage(BaseModel):
    items: list[WorkbenchNewsItem]
    next_before: int | None


class WechatRemoteArticle(BaseModel):
    title: str = ""
    author: str = ""
    digest: str = ""
    content_html: str = ""
    content_source_url: str = ""
    thumb_media_id: str = ""
    thumb_url: str = ""


class WechatDraftSyncArticle(BaseModel):
    title: str = Field(min_length=1, max_length=64)
    author: str = Field(default="", max_length=16)
    digest: str = Field(default="", max_length=120)
    content_html: str = Field(min_length=1, max_length=200_000)
    content_source_url: str = Field(default="", max_length=2048)
    thumb_media_id: str = Field(default="", max_length=256)


class WechatDraftSyncRequest(BaseModel):
    articles: list[WechatDraftSyncArticle] = Field(min_length=1, max_length=5)


class WechatDraftSyncResult(BaseModel):
    media_id: str
    article_count: int


__all__ = [
    "ArticleFieldsField",
    "AutoRegisterSiteRequest",
    "ContentGenerateRequest",
    "ContentGenerateResponse",
    "CrawledArticle",
    "CrawlerRuleField",
    "GenerateContentsResponse",
    "ItemSelectorField",
    "LegacyNewsGenerateResponse",
    "NewsGenerateResponse",
    "NotificationField",
    "NotificationPage",
    "NotificationQuery",
    "PaginationField",
    "RegisterSiteRequest",
    "RegisterSiteResponse",
    "RequestField",
    "RuleExecuteRequest",
    "RuleExecuteResponse",
    "SectionRuleField",
    "SiteEnabledRequest",
    "SiteField",
    "SiteSummary",
    "SyncResult",
    "ValueSelectorField",
    "WebsiteAnalyzeRequest",
    "WebsiteAnalyzeResponse",
    "WechatAccountField",
    "WechatAccountSearchRequest",
    "WechatAccountSearchResponse",
    "WechatDraftGenerateResponse",
    "WechatDraftSyncArticle",
    "WechatDraftSyncRequest",
    "WechatDraftSyncResult",
    "WechatRemoteArticle",
    "WechatSessionRequest",
    "WechatSessionResponse",
    "WechatSourceRequest",
    "WechatTemplateArticle",
]
