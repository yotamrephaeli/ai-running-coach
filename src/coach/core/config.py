"""Application settings. Secrets are read only through this object."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    default_timezone: str = "Asia/Jerusalem"

    database_url: SecretStr
    redis_url: SecretStr
    encryption_keys: SecretStr

    signup_allowlist: str = ""
    session_ttl_days: int = 30
    cookie_secure: bool = True

    @property
    def allowed_signup_emails(self) -> frozenset[str]:
        return frozenset(
            email.strip().lower() for email in self.signup_allowlist.split(",") if email.strip()
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
