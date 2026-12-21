import asyncio
import json
from unittest.mock import AsyncMock, patch

from langchain.agents.middleware import ToolErrorMiddleware
from langchain.agents.structured_output import ToolStrategy

from app.policy.api.schema import ContentGenerateRequest, NewsGenerateResponse
from app.policy.workflow import ml_news_agent


def test_news_agent_receives_raw_html_and_mineru() -> None:
    captured = {}
    raw_html = "<article><h1>测试通知</h1><a href='/file.pdf'>附件</a></article>"

    class FakeAgent:
        async def ainvoke(self, state):
            captured["state"] = state
            return {
                "structured_response": {
                    "notification_id": 7,
                    "title": "测试通知",
                    "digest": "测试摘要",
                    "content_html": "<h2>测试正文</h2><p><a href=\"https://example.com/file.pdf\">附件</a></p>",
                }
            }

    def create_fake_agent(**kwargs):
        captured.update(kwargs)
        return FakeAgent()

    async def run() -> NewsGenerateResponse:
        with (
            patch.object(
                ml_news_agent,
                "collect_draft_html",
                AsyncMock(
                    return_value=(
                        {
                            "id": 7,
                            "title": "测试通知",
                            "site_name": "测试网站",
                            "source_type": "website",
                        },
                        "https://example.com/7",
                        raw_html,
                    )
                ),
            ),
            patch.object(ml_news_agent, "create_agent", create_fake_agent),
            patch.object(
                ml_news_agent.LLMCreator,
                "get_llm",
                AsyncMock(return_value=object()),
            ),
        ):
            return await ml_news_agent.generate_news_with_agent(
                ContentGenerateRequest(notification_id=7)
            )

    result = asyncio.run(run())
    message = captured["state"]["messages"][0]["content"]
    source = json.loads(message.split("：\n", 1)[1])

    assert isinstance(captured["response_format"], ToolStrategy)
    assert captured["response_format"].schema is NewsGenerateResponse
    assert "可点击的原始下载链接" in captured["system_prompt"]
    assert [tool.name for tool in captured["tools"]] == ["parse_document_with_mineru"]
    assert isinstance(captured["middleware"][0], ToolErrorMiddleware)
    assert source == {
        "title": "测试通知",
        "site_name": "测试网站",
        "source_type": "website",
        "url": "https://example.com/7",
        "raw_html": raw_html,
    }
    assert result.notification_id == 7
    assert (
        result.content_html
        == '<h2>测试正文</h2><p><a href="https://example.com/file.pdf">附件</a></p>'
    )
    assert "content_markdown" not in result.model_dump()
