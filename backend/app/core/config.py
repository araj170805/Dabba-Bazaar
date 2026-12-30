"""Application configuration powered by Pydantic Settings."""

from functools import lru_cache
import json
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


EnvironmentType = Literal["development", "testing", "production"]
LogLevelType = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
JwtAlgorithmType = Literal["HS256", "HS384", "HS512"]

_DEV_DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://postgres:postgres@localhost:5432/tiffinconnect"
)
_INSECURE_SECRET_MARKERS = (
    "changeme",
    "replace-with",
    "insecure",
    "dev-only",
    "dev-secret",
    "test-only",
    "secret-key",
    "password",
)


class Settings(BaseSettings):
    """Centralized application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    APP_NAME: str = "TiffinConnect API"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: EnvironmentType = "development"
    DEBUG: bool = False

    API_V1_PREFIX: str = "/api/v1"

    DATABASE_URL: str = _DEV_DEFAULT_DATABASE_URL
    DB_POOL_SIZE: int = Field(default=5, ge=1, le=100)
    DB_MAX_OVERFLOW: int = Field(default=10, ge=0, le=100)
    DB_POOL_TIMEOUT: int = Field(default=30, ge=1, le=300)
    DB_POOL_RECYCLE: int = Field(default=1800, ge=60, le=86400)
    DB_ECHO: bool = False

    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )
    LOG_LEVEL: LogLevelType = "INFO"

    # JWT & Session Configuration
    JWT_SECRET_KEY: str | None = None
    JWT_ALGORITHM: JwtAlgorithmType = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=15, ge=1, le=1440)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=7, ge=1, le=90)

    @field_validator("API_V1_PREFIX")
    @classmethod
    def validate_api_prefix(cls, value: str) -> str:
        """Ensure API prefix starts with '/' and has no trailing slash."""
        cleaned = value.strip()
        if not cleaned.startswith("/"):
            cleaned = f"/{cleaned}"
        return cleaned.rstrip("/") or "/api/v1"

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> list[str]:
        """Parse CORS origins from JSON array or comma-separated string."""
        if value is None:
            return []
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("CORS_ORIGINS JSON must be a list of strings")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        if isinstance(value, (list, tuple)):
            return [str(item).strip() for item in value if str(item).strip()]
        raise ValueError("Invalid CORS_ORIGINS format")

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def normalize_log_level(cls, value: object) -> str:
        """Normalize log level to uppercase."""
        if isinstance(value, str):
            return value.strip().upper()
        return str(value)

    @model_validator(mode="after")
    def validate_environment_rules(self) -> "Settings":
        """Enforce stricter configuration guarantees in production."""
        if self.JWT_SECRET_KEY is not None and len(self.JWT_SECRET_KEY.strip()) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters long")

        if self.ENVIRONMENT == "production":
            if self.DEBUG:
                raise ValueError("DEBUG must be False in production")
            if "DATABASE_URL" not in self.model_fields_set or not self.DATABASE_URL:
                raise ValueError("DATABASE_URL must be explicitly set in production")
            if self.DATABASE_URL == _DEV_DEFAULT_DATABASE_URL:
                raise ValueError(
                    "Default development DATABASE_URL cannot be used in production"
                )
            if not self.DATABASE_URL.startswith("postgresql"):
                raise ValueError("Production DATABASE_URL must use PostgreSQL")
            if not self.CORS_ORIGINS or "*" in self.CORS_ORIGINS:
                raise ValueError(
                    "CORS_ORIGINS must specify explicit origins (not '*') in production"
                )
            if (
                "JWT_SECRET_KEY" not in self.model_fields_set
                or not self.JWT_SECRET_KEY
            ):
                raise ValueError("JWT_SECRET_KEY must be explicitly set in production")
            lowered_secret = self.JWT_SECRET_KEY.lower()
            if any(marker in lowered_secret for marker in _INSECURE_SECRET_MARKERS):
                raise ValueError(
                    "JWT_SECRET_KEY must not use an insecure or placeholder value in production"
                )
        return self

    @property
    def is_development(self) -> bool:
        return self.ENVIRONMENT == "development"

    @property
    def is_testing(self) -> bool:
        return self.ENVIRONMENT == "testing"

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
