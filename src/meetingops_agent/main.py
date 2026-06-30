from __future__ import annotations

import logging
from pathlib import Path

from .config import Settings
from .discord_bot import MeetingOpsBot, llm_status_line
from .logging_setup import configure_logging

logger = logging.getLogger(__name__)


def resolve_log_file(settings: Settings) -> str:
    if settings.log_file:
        return settings.log_file
    return str(Path(settings.database_path).parent / "meetingops.log")


def main() -> None:
    settings = Settings.from_env()
    configure_logging(level=settings.log_level, log_file=resolve_log_file(settings))
    logger.info(
        "Starting MeetingOps: db=%s poll=%ss fireflies_key=%s discord_token=%s",
        settings.database_path,
        settings.fireflies_poll_seconds,
        "set" if settings.fireflies_api_key else "MISSING",
        "set" if settings.discord_bot_token else "MISSING",
    )
    logger.info(llm_status_line(settings))
    bot = MeetingOpsBot(settings)
    bot.run(settings.discord_bot_token)


if __name__ == "__main__":
    main()
