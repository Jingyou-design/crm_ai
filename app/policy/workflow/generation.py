import asyncio
import json
import logging

from app.policy.api.schema import (
    ContentGenerateRequest,
    GenerationDraftField,
    GenerationDraftPatch,
    GenerationItemField,
    GenerationTaskField,
    GenerationTaskRequest,
    LegacyNewsGenerateResponse,
    NewsGenerateResponse,
    WechatDraftGenerateResponse,
    WorkbenchNewsItem,
    WorkbenchNewsPage,
    WorkbenchNewsPublish,
    WorkbenchNewsReceipt,
)
from app.policy.tools import generation_store
from app.policy.workflow.ml_news_agent import generate_news_with_agent
from app.policy.workflow.wechat_agent import generate_draft_with_agent

logger = logging.getLogger(__name__)


def enqueue(request: GenerationTaskRequest) -> int:
    return generation_store.enqueue(
        [(item.notification_id, item.channel) for item in request.items]
    )


def list_tasks() -> list[GenerationTaskField]:
    return [
        GenerationTaskField.model_validate(row) for row in generation_store.list_tasks()
    ]


def list_items(task_id: int) -> list[GenerationItemField]:
    return [
        GenerationItemField.model_validate(row)
        for row in generation_store.list_items(task_id)
    ]


def get_draft(item_id: int) -> GenerationDraftField | None:
    row = generation_store.get_draft(item_id)
    if row is None:
        return None
    article_data = json.loads(row.pop("draft_json"))
    if row["channel"] == "wechat":
        article = WechatDraftGenerateResponse.model_validate(article_data)
        body = article.content_html
    elif "content_html" in article_data:
        article = NewsGenerateResponse.model_validate(article_data)
        body = article.content_html
    else:
        article = LegacyNewsGenerateResponse.model_validate(article_data)
        body = article.content_markdown
    return GenerationDraftField(
        **row, title=article.title, body=body, article=article
    )


def save_draft(item_id: int, draft: GenerationDraftPatch) -> None:
    generation_store.save_draft(item_id, draft.title, draft.body, draft.media_id)


def retry(task_id: int) -> None:
    generation_store.retry(task_id)


def publish_workbench_news(
    item_id: int, request: WorkbenchNewsPublish
) -> WorkbenchNewsReceipt:
    published_at = generation_store.publish_workbench_news(
        item_id, request.title, request.body
    )
    return WorkbenchNewsReceipt(published_at=published_at)


def list_workbench_news(before: int | None) -> WorkbenchNewsPage:
    items, next_before = generation_store.list_workbench_news(before)
    return WorkbenchNewsPage(
        items=[WorkbenchNewsItem.model_validate(item) for item in items],
        next_before=next_before,
    )


async def run_generation_queue() -> None:
    generation_store.resume_interrupted()
    while True:
        item = generation_store.claim_next()
        if item is None:
            await asyncio.sleep(1)
            continue
        request = ContentGenerateRequest(notification_id=item["notification_id"])
        generate = (
            generate_news_with_agent
            if item["channel"] == "news"
            else generate_draft_with_agent
        )
        try:
            result = await generate(request, queued=True)
        except Exception:
            logger.exception("Generation failed for item %s", item["id"])
            generation_store.finish(item["id"], None)
        else:
            generation_store.finish(item["id"], result.model_dump_json())
