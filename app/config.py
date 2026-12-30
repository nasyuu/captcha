"""应用配置与启动校验模块。"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class Settings(BaseSettings):
    """服务运行配置。优先级：进程环境变量 > .env 文件 > 代码默认值。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_HOST: str = Field(default="127.0.0.1", min_length=1)
    APP_PORT: int = Field(default=8000, ge=1, le=65535)
    LOG_LEVEL: LogLevel = "INFO"
    MAX_IMAGE_SIZE: int = Field(default=4_194_304, gt=0)
    MAX_IMAGE_PIXELS: int = Field(default=4_000_000, gt=0)
    REQUEST_TIMEOUT: float = Field(default=3.0, gt=0)
    MAX_PENDING_REQUESTS: int = Field(default=10, ge=0)
    ENABLE_WEB_UI: bool = True
    ENABLE_DOCS: bool = True

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value


def load_settings(env_file: str | Path | None = ".env") -> Settings:
    """加载并校验配置，可传入临时 .env 路径用于测试。"""
    return Settings(_env_file=env_file)  # type: ignore[call-arg]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """返回缓存的默认配置实例。"""
    return load_settings()
