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
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'meeting',
    meeting_id TEXT,
    ordinal INTEGER,
    owner TEXT NOT NULL,
    task TEXT NOT NULL,
    due_label TEXT,
    due_date TEXT,
    constraint_text TEXT,
    discord_mention TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT,
    project TEXT,
    UNIQUE(meeting_id, ordinal)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE INDEX IF NOT EXISTS idx_analyses_created_at ON analyses(created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_meeting ON tasks(meeting_id);
"""

# Columns added after the tasks table already shipped. CREATE TABLE IF NOT EXISTS
# cannot add a column to an existing table, so they need a real ALTER.
_TASK_COLUMN_MIGRATIONS = {
    "project": "ALTER TABLE tasks ADD COLUMN project TEXT",
}


class MeetingStore:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self._migrate_task_columns()
        self.conn.commit()

    def _migrate_task_columns(self) -> None:
        existing = {row["name"] for row in self.conn.execute("PRAGMA table_info(tasks)")}
        for column, statement in _TASK_COLUMN_MIGRATIONS.items():
            if column not in existing:
                self.conn.execute(statement)
                logger.info("Migrated tasks table: added column %s", column)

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

    def analyses_since(self, created_after: str) -> list[dict[str, Any]]:
        """Analyses stored strictly after `created_after`, oldest first."""
        rows = self.conn.execute(
            "SELECT payload FROM analyses WHERE created_at > ? ORDER BY created_at, meeting_id",
            (created_after,),
        ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def latest_analysis(self) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT payload FROM analyses ORDER BY created_at DESC, meeting_id DESC LIMIT 1"
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def recent_analyses(self, limit: int = 5) -> list[dict[str, Any]]:
        """The most recently processed meetings, newest first (drives the picker)."""
        rows = self.conn.execute(
            "SELECT payload FROM analyses ORDER BY created_at DESC, meeting_id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def get_analysis(self, meeting_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT payload FROM analyses WHERE meeting_id = ?", (meeting_id,)
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def open_task_counts(self) -> dict[str, int]:
        """Open task count per meeting, for the picker's descriptions."""
        rows = self.conn.execute(
            "SELECT meeting_id, COUNT(*) AS n FROM tasks "
            "WHERE status = 'pending' AND meeting_id IS NOT NULL GROUP BY meeting_id"
        ).fetchall()
        return {row["meeting_id"]: row["n"] for row in rows}

    # --- meta ----------------------------------------------------------------

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    def all_transcripts(self) -> dict[str, dict[str, Any]]:
        rows = self.conn.execute("SELECT meeting_id, payload FROM transcripts").fetchall()
        return {row["meeting_id"]: json.loads(row["payload"]) for row in rows}

    # --- tasks ---------------------------------------------------------------

    def sync_meeting_tasks(self, rows: list[dict[str, Any]]) -> None:
        """Idempotently insert meeting tasks. INSERT OR IGNORE on (meeting_id,
        ordinal) means re-syncing a meeting never duplicates a row nor resets a
        task already marked done."""
        if not rows:
            return
        self.conn.executemany(
            "INSERT OR IGNORE INTO tasks "
            "(source, meeting_id, ordinal, owner, task, due_label, due_date, "
            "constraint_text, discord_mention, status, created_at, project) VALUES "
            "(:source, :meeting_id, :ordinal, :owner, :task, :due_label, :due_date, "
            ":constraint_text, :discord_mention, :status, :created_at, :project)",
            rows,
        )
        self.conn.commit()

    def add_manual_task(
        self,
        owner: str,
        task: str,
        due_label: str | None,
        due_date: str | None,
        discord_mention: str | None,
        created_at: str,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO tasks (source, owner, task, due_label, due_date, "
            "discord_mention, status, created_at) VALUES "
            "('manual', ?, ?, ?, ?, ?, 'pending', ?)",
            (owner, task, due_label, due_date, discord_mention, created_at),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def set_task_status(self, task_id: int, status: str) -> bool:
        cur = self.conn.execute(
            "UPDATE tasks SET status = ? WHERE id = ?", (status, task_id)
        )
        self.conn.commit()
        return cur.rowcount > 0

    def remove_task(self, task_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def update_task_due(self, task_id: int, due_label: str | None, due_date: str | None) -> bool:
        cur = self.conn.execute(
            "UPDATE tasks SET due_label = ?, due_date = ? WHERE id = ?",
            (due_label, due_date, task_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def open_tasks(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE status = 'pending' ORDER BY id"
        ).fetchall()
        return [dict(row) for row in rows]

    def all_tasks(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        self.conn.close()
