from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from .analyzer import TranscriptAnalyzer
from .fireflies import FirefliesClient, FirefliesRateLimitError
from .formatters import format_meeting, truncate_discord
from .models import MeetingAnalysis
from .runtime import RuntimeStore

logger = logging.getLogger(__name__)

Notify = Callable[[str], Awaitable[bool | None] | bool | None]


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class MeetingOpsOrchestrator:
    def __init__(self, fireflies: FirefliesClient, analyzer: TranscriptAnalyzer, store: RuntimeStore, notify: Notify, message_limit: int = 1900, transcript_limit: int = 5):
        self.fireflies = fireflies
        self.analyzer = analyzer
        self.store = store
        self.notify = notify
        self.message_limit = message_limit
        self.transcript_limit = transcript_limit

    async def _post(self, analysis: MeetingAnalysis) -> bool:
        message = truncate_discord(format_meeting(analysis), self.message_limit)
        delivered = await _maybe_await(self.notify(message))
        if delivered is False:
            logger.warning("Meeting %s not delivered (no channel?); will retry", analysis.meeting_id)
            return False
        self.store.mark_posted(analysis.meeting_id)
        return True

    async def _retry_unposted(self) -> None:
        for analysis in self.store.unposted_analyses():
            try:
                await self._post(analysis)
            except Exception:
                logger.exception("Retrying unposted meeting %s failed", analysis.meeting_id)

    async def poll_once(self) -> int:
        await self._retry_unposted()
        rows = await self.fireflies.list_completed_transcripts(limit=self.transcript_limit)
        processed = 0
        failed = 0
        for row in rows:
            meeting_id = str(row.get("id") or "")
            if not meeting_id or meeting_id in self.store.processed_meeting_ids:
                continue
            try:
                transcript = await self.fireflies.get_transcript(meeting_id)
                analysis = await self.analyzer.analyze(transcript)
                self.store.save_analysis(transcript, analysis, posted=False)
                if await self._post(analysis):
                    processed += 1
            except FirefliesRateLimitError:
                raise
            except Exception as exc:
                failed += 1
                title = str(row.get("title") or meeting_id or "Unknown")
                logger.exception("Processing meeting %s failed: %s", meeting_id, exc)
                await _maybe_await(self.notify(f"🚨 Transcript Processing Failed\nMeeting: {title}"))
        logger.info("Poll complete: found=%d processed=%d failed=%d", len(rows), processed, failed)
        return processed
