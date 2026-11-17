"""Application settings. Secrets are read only through this object."""

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, model_validator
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
    admin_emails: str = ""  # empty: the Garmin personal key owner is the only admin
    session_ttl_days: int = 30

    # Google sign-in is on only when all three are set.
    google_client_id: str = ""
    google_client_secret: SecretStr | None = None
    oauth_state_secret: SecretStr | None = None  # signs the short-lived OAuth state cookie
    public_base_url: str = ""  # e.g. https://coach.example.com; empty: taken from the request
    cookie_secure: bool = True
    privacy_contact_email: str = ""  # shown on the privacy page; empty hides the line

    garmin_personal_api_key: SecretStr | None = None
    garmin_personal_user_email: str = ""
    garmin_personal_key_expires_at: date | None = None
    garmin_personal_base_url: str = "https://personal.connectapi.garmin.com"
    fit_storage_dir: Path = Path("data/fit")

    intervals_api_key: SecretStr | None = None
    intervals_athlete_id: str = ""
    intervals_user_email: str = ""  # empty: same owner as the Garmin personal key
    intervals_base_url: str = "https://intervals.icu/api/v1"

    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-opus-5-5"
    llm_effort: Literal["low", "medium", "high"] = "medium"
    # Thinking counts toward this cap; at 4096 long plan answers ran out before any text.
    llm_max_output_tokens: int = 16000
    llm_max_tool_rounds: int = 8
    llm_context_messages: int = 30
    llm_daily_message_limit: int = 100
    chat_max_message_chars: int = 4000

    @model_validator(mode="after")
    def _safe_in_production(self) -> "Settings":
        """Refuse to start a production server with settings that would leak sessions."""
        if self.app_env != "prod":
            return self
        problems = []
        if not self.cookie_secure:
            problems.append("COOKIE_SECURE must be true")
        if not self.public_base_url.startswith("https://"):
            problems.append("PUBLIC_BASE_URL must be the site's https:// address")
        if problems:
            raise ValueError("unsafe production settings: " + "; ".join(problems))
        return self

    @property
    def allowed_signup_emails(self) -> frozenset[str]:
        return frozenset(
            email.strip().lower() for email in self.signup_allowlist.split(",") if email.strip()
        )

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret and self.oauth_state_secret)

    @property
    def admins(self) -> frozenset[str]:
        listed = self.admin_emails or self.garmin_personal_user_email
        return frozenset(e.strip().lower() for e in listed.split(",") if e.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
