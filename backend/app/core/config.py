"""Application configuration loaded from environment variables and ``.env``.

The settings object is immutable and created once per process via
:func:`get_settings`. Invalid or missing values raise :class:`ConfigurationError`
whose message lists field names and reasons only, never the offending values.
"""

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

_ASYNC_POSTGRES_PREFIX = "postgresql+asyncpg://"
OPENAI_DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
OPENAI_DEFAULT_CHAT_MODEL = "gpt-4o-mini"
OPENAI_DEFAULT_THRESHOLD = 0.70
GEMINI_DEFAULT_THRESHOLD = 0.50
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"
GEMINI_DEFAULT_CHAT_MODEL = "gemini-flash-lite-latest"  # alias: survives model retirements


class ConfigurationError(Exception):
    """Raised when application settings are missing or invalid."""


class Settings(BaseSettings):
    """Validated, immutable application settings.

    Values are read from process environment variables first, then from a
    ``.env`` file in the working directory. Variable names are case-insensitive.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # .env is shared with docker-compose (e.g. POSTGRES_* vars)
        frozen=True,
    )

    # --- General -------------------------------------------------------
    environment: Literal["development", "test", "production"] = Field(
        default="development", description="Deployment environment."
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO", description="Minimum log level."
    )
    cors_origins: list[str] = Field(
        default=["http://localhost:3000", "http://localhost:5173"],
        description="Allowed CORS origins, as a JSON list.",
    )

    # --- Database ------------------------------------------------------
    database_url: SecretStr = Field(
        description="Async SQLAlchemy URL, e.g. postgresql+asyncpg://user:pass@host:5432/db."
    )
    db_pool_size: int = Field(default=10, ge=1, le=100, description="Connection pool size.")
    db_max_overflow: int = Field(default=10, ge=0, le=100, description="Extra pool connections.")
    db_pool_timeout: float = Field(default=30.0, gt=0, description="Pool checkout timeout (s).")

    # --- LLM provider (OpenAI or Gemini) --------------------------------
    llm_provider: Literal["openai", "gemini"] = Field(
        default="openai",
        description=(
            "Provider for chat AND embeddings. 'gemini' uses Google's OpenAI-compatible endpoint. "
            "Vectors of different providers are not comparable: re-upload documents after "
            "switching."
        ),
    )
    openai_api_key: SecretStr | None = Field(
        default=None,
        min_length=1,
        validate_default=True,
        description="OpenAI API key (required for LLM_PROVIDER=openai).",
    )
    gemini_api_key: SecretStr | None = Field(
        default=None,
        min_length=1,
        validate_default=True,
        description="Gemini API key (required for LLM_PROVIDER=gemini).",
    )
    gemini_base_url: str = Field(
        default=GEMINI_OPENAI_BASE_URL, min_length=1, description="Gemini OpenAI-compatible URL."
    )
    openai_timeout: float = Field(default=30.0, gt=0, description="Provider request timeout (s).")
    # The model defaults depend on the provider; see ``_provider_model_defaults``.
    embedding_model: str = Field(default="text-embedding-3-small", min_length=1)
    embedding_dimensions: int = Field(default=1536, gt=0)
    embedding_batch_size: int = Field(
        default=64, ge=1, le=64, description="Chunks per embedding request (max 64)."
    )
    chat_model: str = Field(default="gpt-4o-mini", min_length=1)
    max_prompt_tokens: int = Field(
        default=8000,
        gt=0,
        le=128_000,
        description=(
            "Hard cap on tokens in the prompt sent to the chat model (system + context + "
            "question), separate from the completion length. Retrieved chunks are dropped, "
            "lowest-ranked first, until the prompt fits."
        ),
    )

    # --- Retrieval & ingestion ----------------------------------------
    retrieval_top_k: int = Field(default=5, ge=1, le=50)
    similarity_threshold: float = Field(
        default=OPENAI_DEFAULT_THRESHOLD,
        ge=0.0,
        le=1.0,
        description="Minimum cosine similarity (defaults to 0.50 with LLM_PROVIDER=gemini).",
    )
    max_upload_size_mb: int = Field(default=20, ge=1, le=20, description="Upload cap (MB).")
    document_storage_dir: Path = Field(
        default=Path("storage/documents"), description="Directory for staged uploads."
    )

    @model_validator(mode="before")
    @classmethod
    def _provider_model_defaults(cls, data: Any) -> Any:
        """Default the model names to the selected provider's models unless set explicitly.

        With Gemini, the OpenAI default names count as "not set": they are what the ``.env``
        template contains, and Gemini cannot serve them (HTTP 404).
        """
        if isinstance(data, dict) and data.get("llm_provider") == "gemini":
            data = dict(data)
            for field, openai_default, gemini_default in (
                ("embedding_model", OPENAI_DEFAULT_EMBEDDING_MODEL, GEMINI_DEFAULT_EMBEDDING_MODEL),
                ("chat_model", OPENAI_DEFAULT_CHAT_MODEL, GEMINI_DEFAULT_CHAT_MODEL),
            ):
                if data.get(field) in (None, "", openai_default):
                    data[field] = gemini_default
            # Gemini's cosine similarities run lower than OpenAI's (a good match scores about
            # 0.55-0.65), so OpenAI's 0.70 cutoff would discard every chunk.
            if _is_unset_or(data.get("similarity_threshold"), OPENAI_DEFAULT_THRESHOLD):
                data["similarity_threshold"] = GEMINI_DEFAULT_THRESHOLD
        return data

    @field_validator("openai_api_key", "gemini_api_key", mode="after")
    @classmethod
    def _require_selected_provider_key(
        cls, value: SecretStr | None, info: ValidationInfo
    ) -> SecretStr | None:
        """Only the selected provider's key is required. Reported per field, next to any other
        invalid setting (a model-level check would be skipped when another field failed)."""
        provider = info.data.get("llm_provider", "openai")
        selected = "gemini_api_key" if provider == "gemini" else "openai_api_key"
        if value is None and info.field_name == selected:
            raise ValueError(f"required when LLM_PROVIDER={provider}")
        return value

    @property
    def llm_api_key(self) -> SecretStr | None:
        """The API key of the selected provider."""
        return self.gemini_api_key if self.llm_provider == "gemini" else self.openai_api_key

    @property
    def llm_base_url(self) -> str | None:
        """Override URL for the provider's API; ``None`` means the OpenAI default."""
        return self.gemini_base_url if self.llm_provider == "gemini" else None

    @field_validator("database_url", mode="after")
    @classmethod
    def _require_asyncpg_url(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(_ASYNC_POSTGRES_PREFIX):
            msg = f"must start with '{_ASYNC_POSTGRES_PREFIX}'"
            raise ValueError(msg)
        return value

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024


def _is_unset_or(value: object, default: float) -> bool:
    """Whether ``value`` (a number, or env text) is absent or equals ``default``."""
    if value is None or value == "":
        return True
    try:
        return float(str(value)) == default
    except ValueError:
        return False  # invalid text: let field validation report it


def _format_validation_error(error: ValidationError) -> str:
    """Summarise a validation error without echoing any input values."""
    lines = [
        f"  - {'.'.join(str(part) for part in item['loc']).upper() or 'settings'}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False)
    ]
    return "Invalid application configuration:\n" + "\n".join(lines)


def load_settings() -> Settings:
    """Build a fresh :class:`Settings`, translating failures to ConfigurationError."""
    try:
        return Settings()
    except ValidationError as exc:
        raise ConfigurationError(_format_validation_error(exc)) from None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance, creating it on first use."""
    return load_settings()
