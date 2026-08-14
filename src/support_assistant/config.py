from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    chat_model: str = ""
    chroma_path: str = ""
    embedding_model: str = ""
    host: str = "0.0.0.0"
    openrouter_api_key: str = ""
    openrouter_base_url: str = ""
    port: int = 8000
    vault_path: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
