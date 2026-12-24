from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime configuration. All fields can be overridden with ORDERWEAVE_* env vars."""

    model_config = SettingsConfigDict(
        env_prefix="ORDERWEAVE_",
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "OrderWeave"
    db_path: str = str(ROOT_DIR / "var" / "orderweave.db")
    llm_provider: Literal["auto", "openai", "offline"] = "auto"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.deepseek.com"
    openai_model: str = "deepseek-chat"
    openai_temperature: float = 0.0
    openai_max_tokens: int = 900
    openai_timeout_seconds: float = 60.0
    max_model_calls_per_turn: int = 8
    max_handoffs: int = 3
    pending_ttl_seconds: int = 900
    # Context window for role / triage calls.
    max_history_messages: int = 30
    max_history_chars: int = 12000
    max_tool_result_chars: int = 6000
    max_handoff_context_chars: int = 1800
    # A low-confidence primary intent with a clarify question must clarify, not
    # silently fall through to a business role.
    clarify_confidence_threshold: float = 0.5

    def effective_provider(self) -> str:
        if self.llm_provider == "auto":
            return "openai" if self.openai_api_key.strip() else "offline"
        return self.llm_provider

    def public_summary(self) -> dict:
        return {
            "provider": self.effective_provider(),
            "model": self.openai_model if self.effective_provider() == "openai" else "offline-rules",
            "base_url": self.openai_base_url if self.effective_provider() == "openai" else None,
            "max_model_calls_per_turn": self.max_model_calls_per_turn,
        }


def _fill_standard_keys(settings: Settings) -> Settings:
    """Accept common API key env names without making them required."""
    if not settings.openai_api_key:
        for name in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
            value = os.environ.get(name)
            if value:
                settings.openai_api_key = value
                break
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return _fill_standard_keys(Settings())


def reset_settings_cache() -> None:
    get_settings.cache_clear()
