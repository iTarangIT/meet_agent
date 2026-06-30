from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp

from .models import Transcript

logger = logging.getLogger(__name__)


class FirefliesRateLimitError(RuntimeError):
    def __init__(self, message: str, retry_after: datetime | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class _TransientFirefliesError(RuntimeError):
    """Internal marker for retryable Fireflies responses (HTTP 5xx)."""


class FirefliesClient:
    def __init__(
        self,
        api_key: str,
        session: aiohttp.ClientSession,
        api_url: str = "https://api.fireflies.ai/graphql",
        max_retries: int = 3,
        retry_base_seconds: float = 2.0,
        sleep=asyncio.sleep,
    ):
        self.api_key = api_key
        self.session = session
        self.api_url = api_url
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self._sleep = sleep

    async def _graphql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        body = {"query": query, "variables": variables or {}}
        attempt = 0
        while True:
            try:
                async with self.session.post(self.api_url, json=body, headers=headers) as resp:
                    text = await resp.text()
                    if resp.status == 429:
                        raise FirefliesRateLimitError(
                            f"Fireflies HTTP 429: {text[:500]}",
                            _retry_after_from_headers(resp.headers),
                        )
                    if resp.status >= 500:
                        raise _TransientFirefliesError(f"Fireflies HTTP {resp.status}: {text[:500]}")
                    if resp.status >= 400:
                        raise RuntimeError(f"Fireflies HTTP {resp.status}: {text[:500]}")
                    payload = await resp.json()
                    if payload.get("errors"):
                        _raise_graphql_errors(payload["errors"])
                    return payload.get("data") or {}
            except (_TransientFirefliesError, aiohttp.ClientError) as exc:
                if attempt >= self.max_retries:
                    logger.error("Fireflies request failed after %d retries: %s", attempt, exc)
                    raise RuntimeError(str(exc)) from exc
                delay = self.retry_base_seconds * (2 ** attempt)
                logger.warning(
                    "Fireflies transient error (attempt %d/%d), retrying in %.1fs: %s",
                    attempt + 1, self.max_retries, delay, exc,
                )
                attempt += 1
                await self._sleep(delay)

    async def list_completed_transcripts(self, limit: int = 20) -> list[dict[str, Any]]:
        # Fireflies GraphQL field names have changed over time. This query uses commonly
        # supported metadata fields and avoids fetching full sentence arrays until a
        # specific unprocessed meeting is selected. This keeps polling lightweight and
        # reduces Fireflies rate-limit pressure.
        query = """
        query RecentTranscripts($limit: Int) {
          transcripts(limit: $limit) {
            id
            title
            date
            transcript_url
            duration
          }
        }
        """
        data = await self._graphql(query, {"limit": limit})
        rows = data.get("transcripts") or []
        if isinstance(rows, dict):
            rows = rows.get("data") or rows.get("transcripts") or []
        return [row for row in rows if self._is_completed(row)]

    async def get_transcript(self, transcript_id: str) -> Transcript:
        query = """
        query Transcript($id: String!) {
          transcript(id: $id) {
            id
            title
            date
            transcript_url
            summary {
              overview
              short_summary
              bullet_gist
              notes
              action_items
              topics_discussed
            }
            speakers { name }
            sentences { text speaker_name start_time }
          }
        }
        """
        data = await self._graphql(query, {"id": transcript_id})
        row = data.get("transcript") or {}
        if not row:
            raise RuntimeError(f"Transcript not found: {transcript_id}")
        return transcript_from_fireflies(row)

    @staticmethod
    def _is_completed(row: dict[str, Any]) -> bool:
        status = str(row.get("status") or row.get("processing_status") or row.get("state") or "completed").lower()
        if status in {"processing", "queued", "pending", "in_progress"}:
            return False
        sentences = row.get("sentences") or []
        return bool(row.get("id") and (sentences or row.get("summary") or row.get("transcript_url") or row.get("title")))


def transcript_from_fireflies(row: dict[str, Any]) -> Transcript:
    speakers = row.get("speakers") or []
    participants: list[str] = []
    for speaker in speakers:
        if isinstance(speaker, dict):
            name = speaker.get("name") or speaker.get("speaker_name")
        else:
            name = str(speaker)
        if name and name not in participants:
            participants.append(name)
    lines: list[str] = []
    for sentence in row.get("sentences") or []:
        if isinstance(sentence, str):
            line = sentence.strip()
        else:
            speaker = sentence.get("speaker_name") or sentence.get("speaker") or ""
            text = sentence.get("text") or ""
            line = f"{speaker}: {text}" if speaker else text
            if speaker and speaker not in participants:
                participants.append(speaker)
        if line.strip():
            lines.append(line.strip())
    text = "\n".join(lines) or str(row.get("summary") or "")
    return Transcript(
        id=str(row.get("id") or ""),
        title=str(row.get("title") or "Untitled Meeting"),
        date=_format_fireflies_date(row.get("date")),
        participants=participants,
        text=text,
        link=row.get("transcript_url") or row.get("url"),
        status=row.get("status") or row.get("processing_status") or row.get("state"),
        fireflies_summary=row.get("summary") or {},
    )


def _format_fireflies_date(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        numeric = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            numeric = float(text)
        except ValueError:
            return text
    # Fireflies commonly returns transcript.date as Unix timestamp in milliseconds.
    if numeric > 10_000_000_000:
        numeric /= 1000
    try:
        return datetime.fromtimestamp(numeric, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (OverflowError, OSError, ValueError):
        return str(value)


def _raise_graphql_errors(errors: list[dict[str, Any]]) -> None:
    first = errors[0] if errors else {}
    code = str(first.get("code") or first.get("extensions", {}).get("code") or "").lower()
    status = first.get("extensions", {}).get("status")
    if code == "too_many_requests" or status == 429:
        metadata = first.get("extensions", {}).get("metadata", {}) or {}
        retry_after = _retry_after_from_metadata(metadata)
        message = str(first.get("message") or "Too many Fireflies requests")
        if retry_after:
            message = f"{message} Retry after {retry_after.isoformat()}"
        raise FirefliesRateLimitError(message, retry_after)
    raise RuntimeError(str(errors[:2]))


def _retry_after_from_metadata(metadata: dict[str, Any]) -> datetime | None:
    value = metadata.get("retryAfter") or metadata.get("retry_after")
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    # Fireflies returns retryAfter as a Unix timestamp in milliseconds.
    if numeric > 10_000_000_000:
        numeric /= 1000
    return datetime.fromtimestamp(numeric, tz=timezone.utc)


def _retry_after_from_headers(headers: Any) -> datetime | None:
    value = headers.get("Retry-After") if headers else None
    if not value:
        return None
    try:
        seconds = int(value)
    except ValueError:
        return None
    return datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=seconds)
