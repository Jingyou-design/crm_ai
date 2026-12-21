from enum import Enum, auto
from typing import ClassVar, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.runnables import Runnable
from langchain_deepseek import ChatDeepSeek
from langchain_openai import ChatOpenAI
from pydantic import BaseModel
from tech_system_utils.platform_config import PlatformConfigClient

from app.policy.config.llm_settings import (
    ChatLLMSetting,
    FlashLLMSetting,
    LocalLLMSetting,
    MultiModelLLMSetting,
    ReasonerLLMSetting,
)
from app.policy.config.settings import settings

T = TypeVar("T", bound=BaseModel)


class LLMs(Enum):
    REASONER = auto()
    CHAT = auto()
    MULTI = auto()
    FLASH = auto()
    LOCAL = auto()


class LLMCreator:
    _setting_classes: ClassVar[dict[LLMs, type]] = {
        LLMs.REASONER: ReasonerLLMSetting,
        LLMs.CHAT: ChatLLMSetting,
        LLMs.MULTI: MultiModelLLMSetting,
        LLMs.FLASH: FlashLLMSetting,
        LLMs.LOCAL: LocalLLMSetting,
    }
    _provider_chat_classes: ClassVar[dict[str, type]] = {
        "deepseek": ChatDeepSeek,
        "dashscope": ChatOpenAI,
        "openai_compatible": ChatOpenAI,
    }
    _instances: ClassVar[dict[tuple[LLMs, str], BaseChatModel]] = {}
    _platform_client = PlatformConfigClient(
        enabled=settings.platform_config_enabled,
        base_url=settings.platform_config_url,
        token=settings.platform_config_token,
        timeout_seconds=settings.platform_config_timeout_seconds,
        cache_ttl_seconds=settings.platform_config_cache_ttl_seconds,
    )

    @classmethod
    async def get_llm(
        cls,
        llm_type: LLMs,
        schema: type[T] | None = None,
        method: str | None = None,
        *,
        retry: bool = True,
        stop_after_attempt: int | None = None,
    ) -> Runnable:
        platform_config = await cls._platform_client.async_get_llm_config(llm_type.name)
        cache_key = (llm_type, platform_config.cache_token() if platform_config else "local")

        if cache_key not in cls._instances:
            resolved_config = platform_config or cls._setting_classes[llm_type]()
            chat_cls = cls._provider_chat_classes.get(resolved_config.provider_type, ChatOpenAI)
            cls._instances[cache_key] = chat_cls(**resolved_config.to_langchain_kwargs())

        llm = cls._instances[cache_key]

        if schema is not None:
            if method is None:
                method = "json_mode"
            llm = llm.with_structured_output(schema, method=method)

        if retry:
            kwargs = {}
            if stop_after_attempt is not None:
                kwargs["stop_after_attempt"] = stop_after_attempt
            llm = llm.with_retry(**kwargs)

        return llm
