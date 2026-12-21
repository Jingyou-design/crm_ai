from langchain_deepseek import ChatDeepSeek

from app.analysis.config.settings import settings


def research_model():
    return ChatDeepSeek(
        model="deepseek-v4-flash",
        api_key=settings.deepseek_api_key,
        base_url="https://api.deepseek.com/v1",
        temperature=0,
        max_tokens=32_768,
        max_retries=1,
        timeout=120,
        extra_body={"thinking": {"type": "disabled"}},
    )
