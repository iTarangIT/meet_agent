from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path

from dotenv import load_dotenv

from .dates import time_in_tz
from .models import LLMProvider

_WEEKDAY_NAMES = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
}


def _int_env(name: str, default: int | None = None) -> int | None:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return int(value)


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _digest_days_env(name: str, default: frozenset[int]) -> frozenset[int]:
    """Parse digest days as 'Mon-Sat', 'Mon,Tue,Wed', or '0,1,2,3,4,5'."""
    value = os.getenv(name)
    if value is None or value == "":
        return default
    text = value.strip().lower()
    match = re.fullmatch(r"(mon|tue|wed|thu|fri|sat|sun)-(mon|tue|wed|thu|fri|sat|sun)", text)
    if match:
        start, end = _WEEKDAY_NAMES[match.group(1)], _WEEKDAY_NAMES[match.group(2)]
        if start <= end:
            return frozenset(range(start, end + 1))
    days: set[int] = set()
    for token in re.split(r"[,\s]+", text):
        if not token:
            continue
        if token in _WEEKDAY_NAMES:
            days.add(_WEEKDAY_NAMES[token])
        elif token.isdigit() and 0 <= int(token) <= 6:
            days.add(int(token))
    return frozenset(days) if days else default


def _csv_env(name: str) -> tuple[str, ...]:
    """Parse a comma-separated env var into an ordered tuple (blank -> empty)."""
    value = os.getenv(name) or ""
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _float_env(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _json_env(name: str, default: dict | None) -> dict:
    """Parse a JSON environment variable into a dict."""
    value = os.getenv(name)
    if value is None or value == "":
        return default or {}
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default or {}


@dataclass(frozen=True)
class Settings:
    discord_bot_token: str
    fireflies_api_key: str
    discord_channel_id: int | None = None
    discord_guild_id: int | None = None
    fireflies_poll_seconds: int = 300
    fireflies_transcript_limit: int = 5
    fireflies_api_url: str = "https://api.fireflies.ai/graphql"
    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o"
    # Fallback LLMs, tried in order when the primary fails (quota, outage, 429).
    # All are served OpenAI-compatibly from one gateway (NVIDIA NIM by default).
    fallback_api_key: str | None = None
    fallback_base_url: str = "https://integrate.api.nvidia.com/v1"
    fallback_models: tuple[str, ...] = ()
    discord_message_limit: int = 1900
    # Discord user mapping: {"Owner Name": "discord_user_id"}
    discord_user_mapping: dict[str, str] = field(default_factory=dict)
    database_path: str = "./data/meetingops.db"
    log_level: str = "INFO"
    log_file: str | None = None
    fireflies_max_retries: int = 3
    fireflies_retry_base_seconds: float = 2.0
    daily_digest_enabled: bool = True
    daily_digest_time: str = "09:30"
    daily_digest_tz: str = "Asia/Kolkata"
    daily_digest_days: frozenset[int] = frozenset({0, 1, 2, 3, 4, 5})  # Mon-Sat

    def digest_time_obj(self) -> time:
        return time_in_tz(self.daily_digest_time, self.daily_digest_tz)

    def llm_providers(self) -> list[LLMProvider]:
        """The primary LLM followed by its fallbacks, in the order they are tried."""
        providers: list[LLMProvider] = []
        if self.openai_api_key:
            providers.append(
                LLMProvider(
                    name="openai",
                    base_url=self.openai_base_url,
                    api_key=self.openai_api_key,
                    model=self.openai_model,
                )
            )
        for model in self.fallback_models:
            if not self.fallback_api_key:
                break
            providers.append(
                LLMProvider(
                    name=model.split("/")[-1],
                    base_url=self.fallback_base_url,
                    api_key=self.fallback_api_key,
                    model=model,
                    json_mode=False,  # the gateway may not honour response_format
                    disable_thinking="deepseek" in model.lower(),
                )
            )
        return providers

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env") -> "Settings":
        if env_file:
            load_dotenv(env_file)
        discord_token = os.getenv("DISCORD_BOT_TOKEN", "")
        fireflies_key = os.getenv("FIREFLIES_API_KEY", "")
        if not discord_token:
            raise RuntimeError("DISCORD_BOT_TOKEN is required")
        if not fireflies_key:
            raise RuntimeError("FIREFLIES_API_KEY is required")
        return cls(
            discord_bot_token=discord_token,
            fireflies_api_key=fireflies_key,
            discord_channel_id=_int_env("DISCORD_CHANNEL_ID"),
            discord_guild_id=_int_env("DISCORD_GUILD_ID"),
            fireflies_poll_seconds=_int_env("FIREFLIES_POLL_SECONDS", 300),
            fireflies_transcript_limit=_int_env("FIREFLIES_TRANSCRIPT_LIMIT", 5) or 5,
            fireflies_api_url=os.getenv("FIREFLIES_API_URL", "https://api.fireflies.ai/graphql"),
            openai_api_key=os.getenv("OPENAI_API_KEY") or None,
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o"),
            fallback_api_key=os.getenv("FALLBACK_API_KEY") or None,
            fallback_base_url=os.getenv("FALLBACK_BASE_URL", "https://integrate.api.nvidia.com/v1"),
            fallback_models=_csv_env("FALLBACK_MODELS"),
            discord_message_limit=_int_env("DISCORD_MESSAGE_LIMIT", 1900) or 1900,
            discord_user_mapping=_json_env("DISCORD_USER_MAPPING", {}),
            database_path=os.getenv("DATABASE_PATH", "./data/meetingops.db"),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            log_file=os.getenv("LOG_FILE") or None,
            fireflies_max_retries=_int_env("FIREFLIES_MAX_RETRIES", 3) or 3,
            fireflies_retry_base_seconds=_float_env("FIREFLIES_RETRY_BASE_SECONDS", 2.0),
            daily_digest_enabled=_bool_env("DAILY_DIGEST_ENABLED", True),
            daily_digest_time=os.getenv("DAILY_DIGEST_TIME", "09:30") or "09:30",
            daily_digest_tz=os.getenv("DAILY_DIGEST_TZ", "Asia/Kolkata") or "Asia/Kolkata",
            daily_digest_days=_digest_days_env("DAILY_DIGEST_DAYS", frozenset({0, 1, 2, 3, 4, 5})),
        )