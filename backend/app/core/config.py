"""Application settings loaded from environment variables (no DB/Redis I/O at import time)."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = Field(default="local", alias="APP_ENV")
    app_version: str = Field(default="3.0.0", alias="APP_VERSION")

    database_url: str = Field(
        default="postgresql+asyncpg://127.0.0.1:5432/svs_v3_dev",
        alias="DATABASE_URL",
    )
    migration_database_url: str = Field(default="", alias="MIGRATION_DATABASE_URL")

    redis_queue_url: str = Field(default="redis://127.0.0.1:6379/0", alias="REDIS_QUEUE_URL")
    redis_cache_url: str = Field(default="redis://127.0.0.1:6380/0", alias="REDIS_CACHE_URL")
    redis_key_prefix: str = Field(default="svs:", alias="REDIS_KEY_PREFIX")

    svs_master_key: str = Field(default="", alias="SVS_MASTER_KEY")
    jwt_secret: str = Field(default="", alias="JWT_SECRET")
    internal_secret: str = Field(default="", alias="INTERNAL_SECRET")

    signer_pool_host: str = Field(default="127.0.0.1", alias="SIGNER_POOL_HOST")
    signer_pool_port: int = Field(default=9091, alias="SIGNER_POOL_PORT")
    signer_pool_secret: str = Field(default="", alias="SIGNER_POOL_SECRET")

    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:5176",
            "http://localhost:5176",
            "http://127.0.0.1:5177",
            "http://localhost:5177",
            "http://127.0.0.1:5181",
            "http://localhost:5181",
            "http://127.0.0.1:5182",
            "http://localhost:5182",
        ],
        alias="CORS_ORIGINS",
    )

    access_token_expire_minutes: int = Field(default=15, alias="ACCESS_TOKEN_EXPIRE_MINUTES")
    refresh_token_expire_days: int = Field(default=14, alias="REFRESH_TOKEN_EXPIRE_DAYS")
    refresh_grace_window_seconds: int = Field(default=5, alias="REFRESH_GRACE_WINDOW_SECONDS")
    email_token_expire_minutes: int = Field(default=15, alias="EMAIL_TOKEN_EXPIRE_MINUTES")
    ws_ticket_ttl_seconds: int = Field(default=30, alias="WS_TICKET_TTL_SECONDS")

    login_max_failed_attempts: int = Field(default=5, alias="LOGIN_MAX_FAILED_ATTEMPTS")
    login_lockout_minutes: int = Field(default=15, alias="LOGIN_LOCKOUT_MINUTES")
    otp_max_failed_attempts: int = Field(default=5, alias="OTP_MAX_FAILED_ATTEMPTS")
    trusted_proxy_ips: str = Field(
        default="127.0.0.1,::1,172.16.0.0/12,10.0.0.0/8",
        alias="TRUSTED_PROXY_IPS",
    )
    anti_replay_strict: bool | None = Field(default=None, alias="ANTI_REPLAY_STRICT")
    anti_replay_window_seconds: int = Field(default=90, alias="ANTI_REPLAY_WINDOW_SECONDS")
    anti_replay_ttl_seconds: int = Field(default=180, alias="ANTI_REPLAY_TTL_SECONDS")

    smtp_host: str = Field(default="", alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    smtp_user: str = Field(default="", alias="SMTP_USER")
    smtp_password: str = Field(default="", alias="SMTP_PASSWORD")
    smtp_from: str = Field(default="noreply@shopeevideostudio.local", alias="SMTP_FROM")
    smtp_use_tls: bool = Field(default=True, alias="SMTP_USE_TLS")

    desktop_download_version: str = Field(default="3.0.0", alias="DESKTOP_DOWNLOAD_VERSION")
    desktop_download_url: str = Field(default="/downloads/ShopeeVideo.exe", alias="DESKTOP_DOWNLOAD_URL")

    db_pool_size: int = Field(default=10, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=20, alias="DB_MAX_OVERFLOW")

    bootstrap_admin_email: str = Field(default="", alias="SVS_BOOTSTRAP_ADMIN_EMAIL")
    bootstrap_admin_password: str = Field(default="", alias="SVS_BOOTSTRAP_ADMIN_PASSWORD")
    bootstrap_admin_name: str = Field(default="Super Admin", alias="SVS_BOOTSTRAP_ADMIN_NAME")

    @field_validator("anti_replay_strict", mode="before")
    @classmethod
    def parse_anti_replay_strict(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in raw.split(",") if item.strip()]
        return value

    @property
    def is_local(self) -> bool:
        return self.app_env.strip().lower() in {"local", "dev", "development", "test"}

    @property
    def effective_anti_replay_strict(self) -> bool:
        if self.anti_replay_strict is not None:
            return bool(self.anti_replay_strict)
        return not self.is_local

    def prefixed_key(self, key: str) -> str:
        prefix = self.redis_key_prefix
        if not prefix:
            return key
        return f"{prefix}{key}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def clear_settings_cache() -> None:
    get_settings.cache_clear()
