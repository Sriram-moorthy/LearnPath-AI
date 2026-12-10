"""Application settings loaded from environment variables."""

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file="backend/.env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+psycopg2://localhost/learnpath_ai"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: str = Field(...)
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "learnpath-ai"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 7
    invitation_ttl_days: int = 7
    password_min_length: int = 10

    refresh_cookie_name: str = "refresh_token"
    refresh_cookie_path: str = "/auth"
    cookie_secure: bool = True
    cookie_samesite: str = "lax"
    cookie_domain: str | None = None

    cors_origins: str = ""
    frontend_url: str = "http://localhost:5173"
    login_rate_limit: str = "10/minute"

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    smtp_use_tls: bool = True

    llm_provider: str = "gemini"
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_timeout_seconds: int = 30
    llm_max_retries: int = 1
    llm_backoff_base_seconds: float = 1.0
    llm_backoff_max_total_seconds: float = 20.0
    circuit_breaker_failure_threshold: int = 5
    circuit_breaker_cooldown_seconds: float = 60.0
    quiz_default_question_count: int = 5
    onboarding_default_questions_per_skill: int = 2
    generate_rate_limit: str = "10/hour"
    transcript_prompt_max_chars: int = 12000

    path_skip_score_threshold: int = 80
    path_max_regenerations: int = 3
    path_regenerate_rate_limit: str = "1/10 minutes;5/day"

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return value

    @field_validator("jwt_algorithm")
    @classmethod
    def validate_jwt_algorithm(cls, value: str) -> str:
        if value != "HS256":
            raise ValueError("JWT_ALGORITHM must be HS256")
        return value

    @field_validator("cookie_samesite")
    @classmethod
    def validate_cookie_samesite(cls, value: str) -> str:
        normalized = value.lower()
        if normalized not in {"lax", "strict", "none"}:
            raise ValueError("COOKIE_SAMESITE must be lax, strict, or none")
        return normalized

    @field_validator("llm_provider")
    @classmethod
    def validate_llm_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"gemini", "fake"}:
            raise ValueError("LLM_PROVIDER must be gemini or fake")
        return normalized

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings: Settings | None = None


def get_settings() -> Settings:
    global settings
    if settings is None:
        settings = Settings()
    return settings


def reset_settings() -> None:
    global settings
    settings = None
