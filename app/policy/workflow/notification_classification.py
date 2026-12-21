import json
from itertools import batched

from pydantic import BaseModel, Field, StrictBool

from app.policy import database
from app.policy.config import LLMCreator, LLMs
from app.policy.prompt.notification_classification_prompt import (
    NOTIFICATION_CLASSIFICATION_PROMPT,
)


class NotificationClassification(BaseModel):
    index: int = Field(ge=0, strict=True)
    is_project_application: StrictBool


class NotificationClassifications(BaseModel):
    results: list[NotificationClassification]


async def classify_and_save_notifications(
    site_id: int, items: list[dict]
) -> dict[str, int]:
    unique_items: dict[str, dict] = {}
    for item in items:
        unique_items.setdefault(item["url"], dict(item))
    existing = database.existing_notification_urls(site_id, list(unique_items))
    new_items = [item for url, item in unique_items.items() if url not in existing]
    if new_items:
        model = await LLMCreator.get_llm(
            LLMs.FLASH, schema=NotificationClassifications, retry=False
        )
        for batch in batched(new_items, 50):
            result = NotificationClassifications.model_validate(
                await model.ainvoke(
                    [
                        {
                            "role": "system",
                            "content": NOTIFICATION_CLASSIFICATION_PROMPT,
                        },
                        {
                            "role": "user",
                            "content": json.dumps(
                                [
                                    {"index": index, "title": item["title"]}
                                    for index, item in enumerate(batch)
                                ],
                                ensure_ascii=False,
                            ),
                        },
                    ]
                )
            )
            if sorted(item.index for item in result.results) != list(range(len(batch))):
                raise ValueError("通知分类结果存在遗漏、重复或无效序号")
            for classification in result.results:
                batch[classification.index]["is_project_application"] = (
                    classification.is_project_application
                )
    return database.save_notifications(site_id, list(unique_items.values()))
