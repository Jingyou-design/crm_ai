import asyncio
import logging
import random
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from app.policy import database
from app.policy.api.schema import (
    CrawlerRuleField,
    NotificationField,
    NotificationPage,
    NotificationQuery,
    NotificationReviewRequest,
    RegisterSiteRequest,
    RegisterSiteResponse,
    ReviewBatchField,
    RuleExecuteRequest,
    SiteEnabledRequest,
    SiteSummary,
    SyncResult,
    WechatAccountField,
    WechatAccountSearchRequest,
    WechatAccountSearchResponse,
    WechatAccountStatus,
    WechatLoginState,
    WechatSourceRequest,
)
from app.policy.config import settings
from app.policy.tools import wechat_login
from app.policy.tools.search import build_search_terms
from app.policy.tools.wechat_source import fetch_articles, search_accounts
from app.policy.workflow.executor import execute_rule
from app.policy.workflow.notification_classification import (
    classify_and_save_notifications,
)

logger = logging.getLogger(__name__)
_sync_lock = asyncio.Lock()
_WECHAT_TIMEZONE = timezone(timedelta(hours=8))
_WECHAT_WINDOWS = (
    (time(11), time(11, 30)),
    (time(15, 30), time(16, 30)),
    (time(16, 30), time(17)),
    (time(17), time(18)),
)


def _sync_result(
    *,
    site_id: int,
    status: Literal["succeeded", "failed"],
    stats: dict[str, int] | None = None,
    error: str | None = None,
) -> SyncResult:
    stats = stats or {}
    return SyncResult(
        site_id=site_id,
        status=status,
        found=stats.get("found", 0),
        new=stats.get("new", 0),
        error=error,
    )


async def _execute_and_save(*, site_id: int, rule_json: str) -> SyncResult:
    try:
        rule = CrawlerRuleField.model_validate_json(rule_json)
        result = await execute_rule(
            RuleExecuteRequest(rule=rule, max_pages=settings.crawler_max_pages)
        )
        stats = await classify_and_save_notifications(
            site_id, [item.model_dump() for item in result.items]
        )
        database.update_site_status(site_id, None)
        return _sync_result(site_id=site_id, status="succeeded", stats=stats)
    except Exception as error:  # noqa: BLE001 - 单站失败不能中断其余站点。
        message = str(error)
        database.update_site_status(site_id, message)
        return _sync_result(site_id=site_id, status="failed", error=message)


async def _sync_source(row: dict) -> SyncResult:
    if row["source_type"] == "wechat":
        try:
            items = await fetch_articles(row["source_key"])
            stats = await classify_and_save_notifications(row["site_id"], items)
            database.update_site_status(row["site_id"], None)
            return _sync_result(site_id=row["site_id"], status="succeeded", stats=stats)
        except Exception as error:  # noqa: BLE001 - 单来源失败不能中断其余来源。
            message = str(error)
            database.update_site_status(row["site_id"], message)
            return _sync_result(site_id=row["site_id"], status="failed", error=message)
    if not row["rule_json"]:
        raise ValueError(f"网站尚未配置抓取规则：{row['site_id']}")
    return await _execute_and_save(site_id=row["site_id"], rule_json=row["rule_json"])


async def register_site(request: RegisterSiteRequest) -> RegisterSiteResponse:
    """先执行候选规则，成功后再保存并写入首批通知。"""
    async with _sync_lock:
        preview = await execute_rule(
            RuleExecuteRequest(rule=request.rule, max_pages=request.max_pages)
        )
        site_id = database.save_site(
            name=request.site.name,
            start_url=request.site.start_url,
            rule_json=request.rule.model_dump_json(
                exclude_defaults=True, exclude_none=True
            ),
        )
        stats = await classify_and_save_notifications(
            site_id, [item.model_dump() for item in preview.items]
        )
        database.update_site_status(site_id, None)
        site = next(item for item in database.list_sites() if item["id"] == site_id)
        return RegisterSiteResponse(
            site=SiteSummary.model_validate(site),
            sync=_sync_result(site_id=site_id, status="succeeded", stats=stats),
        )


async def search_wechat_sources(
    request: WechatAccountSearchRequest,
) -> WechatAccountSearchResponse:
    data = await search_accounts(request.keyword)
    results = [
        WechatAccountField.model_validate(item) for item in data.get("results", [])
    ]
    return WechatAccountSearchResponse(results=results, total=len(results))


async def register_wechat_source(request: WechatSourceRequest) -> RegisterSiteResponse:
    async with _sync_lock:
        site_id = database.save_wechat_source(
            name=request.nickname, fakeid=request.book_id or request.fakeid
        )
        sync = await _sync_source(database.get_source(site_id))
        site = next(item for item in database.list_sites() if item["id"] == site_id)
        return RegisterSiteResponse(site=SiteSummary.model_validate(site), sync=sync)


async def start_wechat_login() -> WechatLoginState:
    state = await wechat_login.start_qr_login()
    return WechatLoginState.model_validate(state, from_attributes=False)


def get_wechat_login_state() -> WechatLoginState:
    return WechatLoginState.model_validate(wechat_login.get_login_state())


async def cancel_wechat_login() -> WechatLoginState:
    await wechat_login.cancel_qr_login()
    return WechatLoginState.model_validate(wechat_login.get_login_state())


def get_wechat_account_status() -> WechatAccountStatus:
    return WechatAccountStatus.model_validate(wechat_login.account_status())


async def sync_site(site_id: int) -> SyncResult:
    async with _sync_lock:
        return await _sync_source(database.get_source(site_id))


async def _sync_enabled_source(site_id: int) -> SyncResult | None:
    try:
        row = database.get_source(site_id)
    except database.SourceNotFoundError:
        return None
    return await _sync_source(row) if row["enabled"] else None


async def sync_all(source_type: str | None = None) -> list[SyncResult]:
    async with _sync_lock:
        results = []
        for row in database.enabled_sources(source_type):
            result = await _sync_enabled_source(row["site_id"])
            if result is not None:
                results.append(result)
        return results


def get_site_rule(site_id: int) -> CrawlerRuleField | None:
    with database.connect() as connection:
        row = connection.execute(
            "SELECT rule_json FROM sites WHERE id = ? AND deleted_at IS NULL",
            (site_id,),
        ).fetchone()
    return (
        CrawlerRuleField.model_validate_json(row["rule_json"])
        if row and row["rule_json"]
        else None
    )


async def list_sites() -> list[SiteSummary]:
    return [SiteSummary.model_validate(item) for item in database.list_sites()]


async def set_site_enabled(site_id: int, request: SiteEnabledRequest) -> SiteSummary:
    database.set_site_enabled(site_id, request.enabled)
    item = next(item for item in database.list_sites() if item["id"] == site_id)
    return SiteSummary.model_validate(item)


def delete_site(site_id: int) -> None:
    database.delete_site(site_id)


async def list_notifications(request: NotificationQuery) -> NotificationPage:
    items, total = database.list_notifications(
        limit=request.limit,
        offset=request.offset,
        site_id=request.site_id,
        source_type=request.source_type,
        section=request.section,
        days=request.days,
        search_terms=build_search_terms(request.q),
        unread_only=request.unread_only,
        project_application_only=request.project_application_only,
        review_status=request.review_status,
        review_batch_id=request.review_batch_id,
    )
    return NotificationPage(
        items=[NotificationField.model_validate(item) for item in items],
        total=total,
    )


async def mark_notification_read(notification_id: int) -> None:
    database.mark_notification_read(notification_id)


def list_review_batches(day: date | None) -> list[ReviewBatchField]:
    return [
        ReviewBatchField.model_validate(batch)
        for batch in database.list_review_batches(day.isoformat() if day else None)
    ]


def submit_review_batch(request: NotificationReviewRequest) -> None:
    database.submit_notification_review(
        request.notification_ids, request.confirmed_resubmissions
    )


def approve_review_batch(batch_id: int, notification_ids: list[int]) -> None:
    database.finish_notification_review(batch_id, notification_ids)


async def scheduler_loop() -> None:
    """网站来源链路：固定间隔轮询。"""
    if settings.crawler_run_on_startup:
        try:
            logger.info("Startup crawler sync finished: %s", await sync_all("website"))
        except Exception:
            logger.exception("Startup crawler sync failed")
    while True:
        await asyncio.sleep(settings.crawler_poll_interval_seconds)
        try:
            logger.info(
                "Scheduled crawler sync finished: %s", await sync_all("website")
            )
        except Exception:
            logger.exception("Scheduled crawler sync failed")


def _next_wechat_run(now: datetime) -> tuple[datetime, datetime]:
    now = now.astimezone(_WECHAT_TIMEZONE)
    day = now.date()
    while True:
        for start_time, end_time in _WECHAT_WINDOWS:
            start = datetime.combine(day, start_time, _WECHAT_TIMEZONE)
            end = datetime.combine(day, end_time, _WECHAT_TIMEZONE)
            if now < end:
                start = max(start, now)
                return start + (end - start) * random.random(), end
        day += timedelta(days=1)


async def wechat_scheduler_loop() -> None:
    """按北京时间每天四个窗口各随机启动一轮，轮内公众号随机错开。"""
    next_window = datetime.now(_WECHAT_TIMEZONE)
    while True:
        now = datetime.now(_WECHAT_TIMEZONE)
        run_at, next_window = _next_wechat_run(max(now, next_window))
        logger.info("Next Wechat sync scheduled at %s", run_at.isoformat())
        await asyncio.sleep(
            max(0, (run_at - datetime.now(_WECHAT_TIMEZONE)).total_seconds())
        )
        if datetime.now(_WECHAT_TIMEZONE) >= next_window:
            continue
        rows = database.enabled_sources("wechat")
        random.shuffle(rows)
        for index, row in enumerate(rows):
            if index:
                await asyncio.sleep(
                    random.uniform(
                        settings.wechat_stagger_min_seconds,
                        settings.wechat_stagger_max_seconds,
                    )
                )
            try:
                async with _sync_lock:
                    result = await _sync_enabled_source(row["site_id"])
                if result is not None:
                    logger.info("Wechat sync finished (%s): %s", row["name"], result)
            except Exception:
                logger.exception("Wechat sync failed: %s", row["name"])


__all__ = [
    "approve_review_batch",
    "cancel_wechat_login",
    "delete_site",
    "get_wechat_account_status",
    "get_wechat_login_state",
    "list_notifications",
    "list_review_batches",
    "list_sites",
    "mark_notification_read",
    "register_site",
    "register_wechat_source",
    "scheduler_loop",
    "search_wechat_sources",
    "set_site_enabled",
    "start_wechat_login",
    "submit_review_batch",
    "sync_all",
    "sync_site",
    "wechat_scheduler_loop",
]
