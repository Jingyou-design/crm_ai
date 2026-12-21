from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")
    deepseek_api_key: SecretStr
    infinity_api_key: SecretStr
    doubao_search_url: str
    exa_api_key: SecretStr
    patenthub_token: SecretStr | None = None


settings = Settings()
