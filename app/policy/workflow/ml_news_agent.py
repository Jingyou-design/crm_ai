import json

from langchain.agents import create_agent
from langchain.agents.middleware import ToolErrorMiddleware
from langchain.agents.structured_output import ToolStrategy

from app.policy.api.schema import ContentGenerateRequest, NewsGenerateResponse
from app.policy.config import LLMCreator, LLMs
from app.policy.prompt.ml_news_agent_prompt import ML_NEWS_AGENT_SYSTEM_PROMPT
from app.policy.tools.mineru import handle_mineru_error, parse_document_with_mineru
from app.policy.workflow.wechat import collect_draft_html


async def generate_news_with_agent(
    request: ContentGenerateRequest, *, queued: bool = False
) -> NewsGenerateResponse:
    item, source_url, raw_html = await collect_draft_html(
        request.notification_id, queued=queued
    )
    agent = create_agent(
        model=await LLMCreator.get_llm(LLMs.FLASH, retry=False),
        tools=[parse_document_with_mineru],
        middleware=[
            ToolErrorMiddleware(
                on_error=handle_mineru_error,
                tools=[parse_document_with_mineru],
            )
        ],
        system_prompt=ML_NEWS_AGENT_SYSTEM_PROMPT,
        response_format=ToolStrategy(NewsGenerateResponse),
        name="government-news-publisher",
    )
    state = await agent.ainvoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": (
                        f"请生成通知 ID {request.notification_id} 的网站内容：\n"
                        + json.dumps(
                            {
                                "title": item["title"],
                                "site_name": item["site_name"],
                                "source_type": item["source_type"],
                                "url": source_url,
                                "raw_html": raw_html,
                            },
                            ensure_ascii=False,
                        )
                    ),
                }
            ]
        }
    )
    return NewsGenerateResponse.model_validate(state["structured_response"])


__all__ = ["generate_news_with_agent"]
