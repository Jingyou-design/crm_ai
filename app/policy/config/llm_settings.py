from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.policy.config.settings import settings


class CommonLLMSetting(BaseSettings):
    provider_type: str
    model: str
    api_key: SecretStr
    base_url: str
    max_retries: int = 10

    def to_langchain_kwargs(self) -> dict[str, object]:
        return self.model_dump(exclude={"provider_type"})


class FlashLLMSetting(CommonLLMSetting):
    provider_type: str = "deepseek"
    model: str = "deepseek-v4-flash"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: SecretStr = SecretStr(settings.deepseek_api_key)
    max_tokens: int = 384_000
    extra_body: dict = {"thinking": {"type": "disabled"}}
    temperature: float = 0


class LocalLLMSetting(CommonLLMSetting):
    provider_type: str = "openai_compatible"
    model: str = "qwen3.8-flash-next"
    base_url: str = "http://47.98.241.196:2224/v1"
    api_key: SecretStr = SecretStr(settings.local_llm_api_key)
    max_tokens: int = 102_400
    extra_body: dict = {"thinking": {"type": "enabled"},"reasoning_effort": "low"}


class ChatLLMSetting(CommonLLMSetting):
    provider_type: str = "deepseek"
    model: str = "deepseek-v4-pro"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: SecretStr = SecretStr(settings.deepseek_api_key)
    max_tokens: int = 384_000
    extra_body: dict = {"thinking": {"type": "disabled"}}


class ReasonerLLMSetting(CommonLLMSetting):
    provider_type: str = "deepseek"
    model: str = "deepseek-v4-pro"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: SecretStr = SecretStr(settings.deepseek_api_key)
    max_tokens: int = 384_000


class MultiModelLLMSetting(CommonLLMSetting):
    provider_type: str = "dashscope"
    model: str = "qwen3.6-plus"
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    api_key: SecretStr = SecretStr(settings.qwen_api_key)
    max_tokens: int = 30000
    extra_body: dict = {"enable_thinking": True, "thinking_budget": 8192}
