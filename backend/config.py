from enum import StrEnum
from functools import lru_cache
from typing import Literal

from pydantic import Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Status(StrEnum):
    """The only states used by the document-processing lifecycle."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "done"
    FAILED = "failed"

    # Keep the prototype's source and wire contracts compatible until the API
    # and frontend lifecycle migration is coordinated in TASK-002/TASK-004.
    DONE = "done"


class ReviewStatus(StrEnum):
    UNREVIEWED = "unreviewed"
    REVIEWED = "reviewed"


OPENROUTER_MODEL_PRESETS = (("OpenRouter Auto", "openrouter/auto"),)
DEEPSEEK_MODEL_PRESETS = (
    ("DeepSeek V4 Flash", "deepseek-v4-flash"),
    ("DeepSeek V4 Pro", "deepseek-v4-pro"),
)
OPENAI_MODEL_PRESETS = (
    ("GPT-4o mini", "gpt-4o-mini"),
    ("GPT-4o", "gpt-4o"),
)


class Settings(BaseSettings):
    """Validated application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    summary_mode: Literal["auto", "demo", "openrouter", "deepseek", "openai"] = "auto"
    openrouter_api_key: SecretStr | None = None
    openrouter_model: str = "openai/gpt-oss-20b:free"
    openrouter_base_url: HttpUrl = "https://openrouter.ai/api/v1"
    deepseek_api_key: SecretStr | None = None
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_base_url: HttpUrl = "https://api.deepseek.com"
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4o-mini"
    openai_base_url: HttpUrl = "https://api.openai.com/v1"
    openrouter_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    openrouter_max_retries: int = Field(default=1, ge=0, le=3)

    max_chunk_size: int = Field(default=8_000, ge=500, le=50_000)
    max_upload_bytes: int = Field(default=50 * 1024 * 1024, ge=1_024, le=100 * 1024 * 1024)
    database_url: str = "sqlite:///./data/document-summary.sqlite3"
    backend_api_url: HttpUrl = "http://127.0.0.1:8000"
    container_backend_api_url: HttpUrl = "http://api:8000"
    history_enabled: bool = True
    public_demo: bool = False
    retention_days: int = Field(default=30, ge=1, le=3650)

    @field_validator("openrouter_model", "deepseek_model", "openai_model", "database_url")
    @classmethod
    def require_non_empty_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @model_validator(mode="after")
    def require_live_credentials(self) -> "Settings":
        required = {
            "openrouter": ("OPENROUTER_API_KEY", self.openrouter_available),
            "deepseek": ("DEEPSEEK_API_KEY", self.deepseek_available),
            "openai": ("OPENAI_API_KEY", self.openai_available),
        }
        if self.summary_mode not in required:
            return self
        variable, available = required[self.summary_mode]
        if not available:
            raise ValueError(f"{variable} is required when SUMMARY_MODE={self.summary_mode}")
        return self

    @staticmethod
    def _key_available(value: SecretStr | None) -> bool:
        if value is None:
            return False
        key = value.get_secret_value().strip().lower()
        placeholders = {
            "",
            "changeme",
            "replace-me",
            "replace_me",
            "your-api-key",
            "your_api_key",
            "your_openrouter_api_key",
            "your_deepseek_api_key",
            "your_openai_api_key",
        }
        return key not in placeholders and not key.startswith("your-")

    @property
    def openrouter_available(self) -> bool:
        return self._key_available(self.openrouter_api_key)

    @property
    def deepseek_available(self) -> bool:
        return self._key_available(self.deepseek_api_key)

    @property
    def openai_available(self) -> bool:
        return self._key_available(self.openai_api_key)

    @property
    def resolved_summary_mode(self) -> Literal["demo", "openrouter", "deepseek", "openai"]:
        if self.summary_mode == "auto":
            for provider in ("openrouter", "deepseek", "openai"):
                if provider in self.available_modes:
                    return provider
            return "demo"
        return self.summary_mode

    @property
    def available_modes(
        self,
    ) -> tuple[Literal["demo", "openrouter", "deepseek", "openai"], ...]:
        providers: list[Literal["demo", "openrouter", "deepseek", "openai"]] = ["demo"]
        if self.openrouter_available:
            providers.append("openrouter")
        if self.deepseek_available:
            providers.append("deepseek")
        if self.openai_available:
            providers.append("openai")
        return tuple(providers)

    @property
    def openrouter_models(self) -> tuple[tuple[str, str], ...]:
        configured = (f"Configured default ({self.openrouter_model})", self.openrouter_model)
        labels_by_id = {configured[1]: configured[0]}
        for label, model_id in OPENROUTER_MODEL_PRESETS:
            labels_by_id.setdefault(model_id, label)
        return tuple((label, model_id) for model_id, label in labels_by_id.items())

    def models_for_provider(self, provider: str) -> tuple[tuple[str, str], ...]:
        configured = {
            "openrouter": self.openrouter_model,
            "deepseek": self.deepseek_model,
            "openai": self.openai_model,
        }.get(provider)
        presets = {
            "openrouter": OPENROUTER_MODEL_PRESETS,
            "deepseek": DEEPSEEK_MODEL_PRESETS,
            "openai": OPENAI_MODEL_PRESETS,
        }.get(provider, ())
        if configured is None:
            return ()
        labels_by_id = {configured: f"Configured default ({configured})"}
        for label, model_id in presets:
            labels_by_id.setdefault(model_id, label)
        return tuple((label, model_id) for model_id, label in labels_by_id.items())

    def default_model_for_provider(self, provider: str) -> str:
        return {
            "openrouter": self.openrouter_model,
            "deepseek": self.deepseek_model,
            "openai": self.openai_model,
        }[provider]


@lru_cache
def get_settings() -> Settings:
    return Settings()


SETTINGS = get_settings()

# Compatibility constants for the prototype modules. New code should receive a
# Settings instance rather than importing these values directly.
MAX_CHUNK_SIZE = SETTINGS.max_chunk_size
MAX_UPLOAD_SIZE = SETTINGS.max_upload_bytes
OPEN_ROUTER_KEY = (
    SETTINGS.openrouter_api_key.get_secret_value() if SETTINGS.openrouter_api_key else None
)
