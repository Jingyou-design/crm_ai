from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings

ROOT_PATH = Path(__file__).resolve().parents[3]
load_dotenv()


class Settings(BaseSettings):
    app_name: str = Field(default="crm-ai")
    platform_config_enabled: bool = Field(False)
    platform_config_url: str = Field(default="")
    platform_config_token: str = Field(default="")
    platform_config_timeout_seconds: float = Field(default=2.0)
    platform_config_cache_ttl_seconds: int = Field(default=120)

    crawler_db_path: str = Field(default=str(ROOT_PATH / "data" / "crawler-runtime.db"))
    crawler_poll_interval_seconds: int = Field(default=300, ge=10)
    crawler_max_pages: int = Field(default=1, ge=1, le=10)
    crawler_scheduler_enabled: bool = True
    crawler_run_on_startup: bool = Field(default=True)
    wechat_credentials_path: str = Field(
        default=str(ROOT_PATH / "data" / "wechat_credentials.json")
    )
    wechat_source_timeout_seconds: float = Field(default=30.0, gt=0)
    # 同一轮内不同公众号之间随机错开 [min, max] 秒，避免同一时刻连发。
    wechat_stagger_min_seconds: int = Field(default=60, ge=0)
    wechat_stagger_max_seconds: int = Field(default=300, ge=0)

    wechat_app_id: str = Field(default="")
    wechat_app_secret: str = Field(default="")
    wechat_default_author: str = Field(default="媒体中心")
    attachment_storage_path: str = Field(
        default=str(ROOT_PATH / "data" / "attachments")
    )
    attachment_public_base_url: str = Field(default="http://localhost:8000")
    local_llm_api_key: str = Field(default="")
    qwen_api_key: str = Field(default="")
    deepseek_api_key: str = Field(...)
    mineru_api_url: str = Field(default="https://mineru.net/api/v4")
    mineru_api_token: str = Field(default="")
    cube_distribution_scope: str = Field(default="")


settings = Settings()
