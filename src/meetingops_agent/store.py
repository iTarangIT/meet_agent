from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_meetings (
    meeting_id TEXT PRIMARY KEY,
    title TEXT,
    processed_at TEXT,
    posted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS analyses (
    meeting_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    date TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS transcripts (
    meeting_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
"""


class MeetingStore:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def upsert_meeting(self, meeting_id: str, title: str, processed_at: str, posted: bool) -> None:
        self.conn.execute(
            "INSERT INTO processed_meetings (meeting_id, title, processed_at, posted) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(meeting_id) DO UPDATE SET title=excluded.title, "
            "processed_at=excluded.processed_at, posted=excluded.posted",
            (meeting_id, title, processed_at, 1 if posted else 0),
        )
        self.conn.commit()

    def save_analysis(self, meeting_id: str, payload: dict[str, Any], date: str | None, created_at: str) -> None:
        self.conn.execute(
            "INSERT INTO analyses (meeting_id, payload, date, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(meeting_id) DO UPDATE SET payload=excluded.payload, "
            "date=excluded.date, created_at=excluded.created_at",
            (meeting_id, json.dumps(payload, ensure_ascii=False), date, created_at),
        )
        self.conn.commit()

    def save_transcript(self, meeting_id: str, payload: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO transcripts (meeting_id, payload) VALUES (?, ?) "
            "ON CONFLICT(meeting_id) DO UPDATE SET payload=excluded.payload",
            (meeting_id, json.dumps(payload, ensure_ascii=False)),
        )
        self.conn.commit()

    def mark_posted(self, meeting_id: str) -> None:
        self.conn.execute(
            "UPDATE processed_meetings SET posted = 1 WHERE meeting_id = ?", (meeting_id,)
        )
        self.conn.commit()

    def processed_ids(self) -> set[str]:
        rows = self.conn.execute("SELECT meeting_id FROM processed_meetings").fetchall()
        return {row["meeting_id"] for row in rows}

    def unposted_ids(self) -> set[str]:
        rows = self.conn.execute(
            "SELECT meeting_id FROM processed_meetings WHERE posted = 0"
        ).fetchall()
        return {row["meeting_id"] for row in rows}

    def all_analyses(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT payload FROM analyses ORDER BY created_at, meeting_id"
        ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def all_transcripts(self) -> dict[str, dict[str, Any]]:
        rows = self.conn.execute("SELECT meeting_id, payload FROM transcripts").fetchall()
        return {row["meeting_id"]: json.loads(row["payload"]) for row in rows}

    def close(self) -> None:
        self.conn.close()
