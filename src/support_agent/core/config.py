from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用全局配置，统一从环境变量与 .env 文件加载。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "dev"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"

    storage_backend: Literal["postgres", "sqlite"] = "sqlite"
    database_url: str = "postgresql+psycopg://support:support@localhost:5434/support_agent"
    sqlite_path: Path = Field(default=Path("data/runtime/support_agent.db"))
    redis_url: str = "redis://localhost:6381/0"

    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_fast_model: str = "deepseek-chat"
    llm_strong_model: str = "deepseek-chat"
    llm_timeout_seconds: float = 60.0

    embedding_api_key: str = ""
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024

    rerank_api_key: str = ""
    rerank_base_url: str = "https://api.siliconflow.cn/v1"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"

    context_max_tokens: int = 6000
    context_compact_trigger_tokens: int = 4200
    agent_max_steps: int = 6

    docs_dir: Path = Field(default=Path("data/docs"))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
