# MeetingOps Agent Production Readiness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make MeetingOps Agent production-ready: durable local persistence, retrievable logs, robust error handling, reliable multilingual (English/Hinglish/Devanagari) extraction with English-only output, and a lean per-person Discord summary format.

**Architecture:** The service stays a single in-process asyncio app with the same data flow (Fireflies → analyzer → store → formatters → Discord). We add a SQLite durability layer beneath `RuntimeStore`, a logging layer, retry/backoff in the Fireflies client, post-after-confirmed semantics in the orchestrator, and extraction/format fixes in the analyzer and formatters.

**Tech Stack:** Python 3.11–3.13, `uv`, stdlib `sqlite3`, stdlib `logging` (`RotatingFileHandler`), `aiohttp`, `discord.py`, OpenAI-compatible `/chat/completions` (model `gpt-4o-mini`). Tests use `pytest` (`asyncio_mode=auto`, `pythonpath=["src"]`) with hand-rolled fakes — no mocking libraries, no new dependencies.

## Global Constraints

- Every new module starts with `from __future__ import annotations`. Domain objects are frozen dataclasses.
- **Never invent data.** Action items require a named owner, exact-transcript evidence, and confidence ≥ `CONFIDENCE_THRESHOLD` (0.85). The new `constraint` field follows the same rule: present only when explicitly stated, else `None`.
- **Evidence is verbatim.** The `evidence` field must remain an exact copy of transcript text (validated in `analyzer._analysis_from_parsed`); never translate or normalize it.
- **English-only output** on the LLM path: summary, decisions, blockers, task, constraint, and owner names are all English; evidence is the only exception.
- No new third-party dependencies. No CI, Docker, or systemd. No external DB/Redis. No LLM provider change.
- Tests assert exact output strings/tuples; when output format changes, update the corresponding assertions in the same task.
- Run the full suite with `uv run --extra dev pytest -q`. Syntax/lint gate: `uv run python -m compileall src tests`.

---

### Task 1: `constraint` field + full-fidelity serialization in `models.py`

**Files:**
- Modify: `src/meetingops_agent/models.py`
- Modify (test assertion only): `tests/test_analyzer.py:166-178`
- Test: `tests/test_models_serialization.py` (create)

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `ActionItem` gains field `constraint: str | None = None`.
  - `Transcript.to_dict() -> dict`, `Transcript.from_dict(d: dict) -> Transcript`
  - `ActionItem.to_dict() -> dict`, `ActionItem.from_dict(d: dict) -> ActionItem`
  - `MeetingAnalysis.to_dict() -> dict`, `MeetingAnalysis.from_dict(d: dict) -> MeetingAnalysis`
  - `MeetingAnalysis.to_structured_json()` now includes a `"constraint"` key per action item.

- [ ] **Step 1: Write the failing test**

Create `tests/test_models_serialization.py`:

```python
from meetingops_agent.models import ActionItem, MeetingAnalysis, Transcript


def test_action_item_has_optional_constraint_defaulting_none():
    item = ActionItem(owner="Aditya", task="Build the API", dueDate="Friday", meetingId="m1")
    assert item.constraint is None


def test_transcript_round_trips_through_dict():
    t = Transcript(
        id="m1", title="Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya", "Kartik"], text="Aditya will build the API.",
        link="https://x/t/m1", status="completed", fireflies_summary={"overview": "x"},
    )
    assert Transcript.from_dict(t.to_dict()) == t


def test_action_item_round_trips_through_dict_including_constraint():
    item = ActionItem(
        owner="Aditya", task="Build the API", dueDate="Friday", meetingId="m1",
        confidence=0.95, evidence="Aditya will build the API by Friday.",
        discordMention="<@111>", status="pending", constraint="after DB schema is finalized",
    )
    assert ActionItem.from_dict(item.to_dict()) == item


def test_meeting_analysis_round_trips_with_nested_action_items():
    analysis = MeetingAnalysis(
        meeting_id="m1", title="Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya"], summary=["Discussed API"], decisions=["Ship it"],
        action_items=[ActionItem("Aditya", "Build the API", "Friday", "m1", 0.95, "Aditya will build the API by Friday.", "<@111>", "pending", "after DB schema")],
        blockers=["CRM creds missing"], flags=["Unmapped participant: Bob"],
        topics=["Api"], transcript_link="https://x", transcript_excerpt="excerpt",
    )
    restored = MeetingAnalysis.from_dict(analysis.to_dict())
    assert restored == analysis


def test_structured_json_includes_constraint_key():
    analysis = MeetingAnalysis(
        meeting_id="m1", title="Sync", date=None, participants=[],
        action_items=[ActionItem("Aditya", "Build the API", "Friday", "m1", 0.95, "Aditya will build the API by Friday.", "<@111>", "pending", "after DB schema")],
    )
    assert analysis.to_structured_json()["actionItems"][0]["constraint"] == "after DB schema"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_models_serialization.py -v`
Expected: FAIL — `ActionItem.__init__() got an unexpected keyword argument 'constraint'` / `AttributeError: ... has no attribute 'to_dict'`.

- [ ] **Step 3: Add the `constraint` field and serialization helpers**

In `src/meetingops_agent/models.py`, add `constraint` to `ActionItem` (after `discordMention`, keeping `status` last is fine — place it before `status` to keep defaults contiguous):

```python
@dataclass(frozen=True)
class ActionItem:
    owner: str
    task: str
    dueDate: str
    meetingId: str
    confidence: float = 0.0
    evidence: str = ""
    discordMention: str | None = None
    status: str = "pending"
    constraint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "owner": self.owner,
            "task": self.task,
            "dueDate": self.dueDate,
            "meetingId": self.meetingId,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "discordMention": self.discordMention,
            "status": self.status,
            "constraint": self.constraint,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ActionItem":
        return cls(
            owner=d["owner"],
            task=d["task"],
            dueDate=d["dueDate"],
            meetingId=d["meetingId"],
            confidence=d.get("confidence", 0.0),
            evidence=d.get("evidence", ""),
            discordMention=d.get("discordMention"),
            status=d.get("status", "pending"),
            constraint=d.get("constraint"),
        )
```

Add to `Transcript`:

```python
    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "date": self.date,
            "participants": list(self.participants),
            "text": self.text,
            "link": self.link,
            "status": self.status,
            "fireflies_summary": self.fireflies_summary,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Transcript":
        return cls(
            id=d["id"],
            title=d["title"],
            date=d.get("date"),
            participants=list(d.get("participants", [])),
            text=d.get("text", ""),
            link=d.get("link"),
            status=d.get("status"),
            fireflies_summary=d.get("fireflies_summary") or {},
        )
```

Add to `MeetingAnalysis` (and update `to_structured_json` to include `constraint`):

```python
    def to_dict(self) -> dict[str, Any]:
        return {
            "meeting_id": self.meeting_id,
            "title": self.title,
            "date": self.date,
            "participants": list(self.participants),
            "summary": list(self.summary),
            "decisions": list(self.decisions),
            "action_items": [item.to_dict() for item in self.action_items],
            "blockers": list(self.blockers),
            "flags": list(self.flags),
            "topics": list(self.topics),
            "transcript_link": self.transcript_link,
            "transcript_excerpt": self.transcript_excerpt,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "MeetingAnalysis":
        return cls(
            meeting_id=d["meeting_id"],
            title=d["title"],
            date=d.get("date"),
            participants=list(d.get("participants", [])),
            summary=list(d.get("summary", [])),
            decisions=list(d.get("decisions", [])),
            action_items=[ActionItem.from_dict(i) for i in d.get("action_items", [])],
            blockers=list(d.get("blockers", [])),
            flags=list(d.get("flags", [])),
            topics=list(d.get("topics", [])),
            transcript_link=d.get("transcript_link"),
            transcript_excerpt=d.get("transcript_excerpt", ""),
        )
```

In the existing `to_structured_json`, add the constraint key inside the action-item dict comprehension:

```python
                    "evidence": item.evidence,
                    "constraint": item.constraint,
```

- [ ] **Step 4: Update the existing structured-json assertion**

In `tests/test_analyzer.py`, the `test_structured_json_schema_uses_null_due_date_when_absent` expected dict must add `"constraint": None`:

```python
    assert analysis.to_structured_json()["actionItems"] == [
        {
            "owner": "Rahul",
            "discordMention": "<@234>",
            "task": "Finish the dashboard",
            "dueDate": None,
            "confidence": 0.9,
            "evidence": "Rahul will finish the dashboard.",
            "constraint": None,
        }
    ]
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_models_serialization.py tests/test_analyzer.py -v`
Expected: PASS (all).

- [ ] **Step 6: Commit**

```bash
git add src/meetingops_agent/models.py tests/test_models_serialization.py tests/test_analyzer.py
git commit -m "feat(models): add constraint field and full-fidelity to_dict/from_dict"
```

---

### Task 2: New configuration settings in `config.py`

**Files:**
- Modify: `src/meetingops_agent/config.py`
- Modify: `.env.example`
- Test: `tests/test_config.py` (create)

**Interfaces:**
- Consumes: nothing.
- Produces: `Settings` gains fields `database_path: str = "./data/meetingops.db"`, `log_level: str = "INFO"`, `log_file: str | None = None`, `fireflies_max_retries: int = 3`, `fireflies_retry_base_seconds: float = 2.0`. All populated in `from_env`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_config.py`:

```python
import os

from meetingops_agent.config import Settings


def test_from_env_defaults_for_new_settings(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "t")
    monkeypatch.setenv("FIREFLIES_API_KEY", "k")
    for var in ("DATABASE_PATH", "LOG_LEVEL", "LOG_FILE", "FIREFLIES_MAX_RETRIES", "FIREFLIES_RETRY_BASE_SECONDS"):
        monkeypatch.delenv(var, raising=False)
    s = Settings.from_env(env_file=None)
    assert s.database_path == "./data/meetingops.db"
    assert s.log_level == "INFO"
    assert s.log_file is None
    assert s.fireflies_max_retries == 3
    assert s.fireflies_retry_base_seconds == 2.0


def test_from_env_reads_new_settings(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "t")
    monkeypatch.setenv("FIREFLIES_API_KEY", "k")
    monkeypatch.setenv("DATABASE_PATH", "/data/x.db")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("LOG_FILE", "/var/log/m.log")
    monkeypatch.setenv("FIREFLIES_MAX_RETRIES", "5")
    monkeypatch.setenv("FIREFLIES_RETRY_BASE_SECONDS", "1.5")
    s = Settings.from_env(env_file=None)
    assert s.database_path == "/data/x.db"
    assert s.log_level == "DEBUG"
    assert s.log_file == "/var/log/m.log"
    assert s.fireflies_max_retries == 5
    assert s.fireflies_retry_base_seconds == 1.5
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_config.py -v`
Expected: FAIL — `AttributeError: 'Settings' object has no attribute 'database_path'`.

- [ ] **Step 3: Add the settings fields and env parsing**

In `src/meetingops_agent/config.py`, add a float helper next to `_int_env`:

```python
def _float_env(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    try:
        return float(value)
    except ValueError:
        return default
```

Add fields to the `Settings` dataclass (after `discord_user_mapping`):

```python
    database_path: str = "./data/meetingops.db"
    log_level: str = "INFO"
    log_file: str | None = None
    fireflies_max_retries: int = 3
    fireflies_retry_base_seconds: float = 2.0
```

In `from_env`, add to the `cls(...)` call:

```python
            database_path=os.getenv("DATABASE_PATH", "./data/meetingops.db"),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            log_file=os.getenv("LOG_FILE") or None,
            fireflies_max_retries=_int_env("FIREFLIES_MAX_RETRIES", 3) or 3,
            fireflies_retry_base_seconds=_float_env("FIREFLIES_RETRY_BASE_SECONDS", 2.0),
```

- [ ] **Step 4: Document the new vars in `.env.example`**

Append to `.env.example`:

```bash
# Persistence & observability
DATABASE_PATH=./data/meetingops.db
LOG_LEVEL=INFO
# LOG_FILE defaults to <database dir>/meetingops.log if unset
# LOG_FILE=./data/meetingops.log

# Fireflies transient-error retry (429/rate-limits are never retried)
FIREFLIES_MAX_RETRIES=3
FIREFLIES_RETRY_BASE_SECONDS=2
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_config.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/meetingops_agent/config.py tests/test_config.py .env.example
git commit -m "feat(config): add persistence, logging, and Fireflies retry settings"
```

---

### Task 3: Logging setup module (`logging_setup.py`)

**Files:**
- Create: `src/meetingops_agent/logging_setup.py`
- Test: `tests/test_logging_setup.py` (create)

**Interfaces:**
- Consumes: nothing.
- Produces: `configure_logging(level: str = "INFO", log_file: str | None = None) -> None` — configures the root logger with a stdout `StreamHandler` and, when `log_file` is given, a `RotatingFileHandler` (maxBytes=5_000_000, backupCount=5). Idempotent (clears existing handlers first). Creates the log file's parent directory.

- [ ] **Step 1: Write the failing test**

Create `tests/test_logging_setup.py`:

```python
import logging
from logging.handlers import RotatingFileHandler

from meetingops_agent.logging_setup import configure_logging


def test_configure_logging_adds_stream_handler_and_sets_level():
    configure_logging(level="DEBUG", log_file=None)
    root = logging.getLogger()
    assert root.level == logging.DEBUG
    assert any(isinstance(h, logging.StreamHandler) for h in root.handlers)


def test_configure_logging_adds_rotating_file_handler(tmp_path):
    log_path = tmp_path / "logs" / "app.log"
    configure_logging(level="INFO", log_file=str(log_path))
    root = logging.getLogger()
    file_handlers = [h for h in root.handlers if isinstance(h, RotatingFileHandler)]
    assert len(file_handlers) == 1
    logging.getLogger("x").info("hello")
    for h in root.handlers:
        h.flush()
    assert log_path.exists()


def test_configure_logging_is_idempotent(tmp_path):
    configure_logging(level="INFO", log_file=str(tmp_path / "a.log"))
    configure_logging(level="INFO", log_file=str(tmp_path / "a.log"))
    root = logging.getLogger()
    # No duplicate handler accumulation across repeated calls.
    assert len([h for h in root.handlers if isinstance(h, RotatingFileHandler)]) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_logging_setup.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'meetingops_agent.logging_setup'`.

- [ ] **Step 3: Implement the module**

Create `src/meetingops_agent/logging_setup.py`:

```python
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def configure_logging(level: str = "INFO", log_file: str | None = None) -> None:
    root = logging.getLogger()
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    # Idempotent: drop any handlers we previously installed.
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    formatter = logging.Formatter(_FORMAT)

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    root.addHandler(stream)

    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            str(path), maxBytes=5_000_000, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_logging_setup.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/meetingops_agent/logging_setup.py tests/test_logging_setup.py
git commit -m "feat(logging): add configure_logging with stdout + rotating file handlers"
```

---

### Task 4: SQLite persistence layer (`store.py`)

**Files:**
- Create: `src/meetingops_agent/store.py`
- Test: `tests/test_store.py` (create)

**Interfaces:**
- Consumes: `models.MeetingAnalysis`, `models.Transcript` (via their `to_dict`/`from_dict`).
- Produces: `MeetingStore` with methods:
  - `__init__(self, path: str)` — creates parent dir, connects, creates tables.
  - `upsert_meeting(meeting_id: str, title: str, processed_at: str, posted: bool) -> None`
  - `save_analysis(meeting_id: str, payload: dict, date: str | None, created_at: str) -> None`
  - `save_transcript(meeting_id: str, payload: dict) -> None`
  - `mark_posted(meeting_id: str) -> None`
  - `processed_ids() -> set[str]`
  - `unposted_ids() -> set[str]` (processed rows with `posted = 0`)
  - `all_analyses() -> list[dict]` (payload dicts, ordered by `created_at` then `meeting_id`)
  - `all_transcripts() -> dict[str, dict]`
  - `close() -> None`

- [ ] **Step 1: Write the failing test**

Create `tests/test_store.py`:

```python
from meetingops_agent.models import ActionItem, MeetingAnalysis, Transcript
from meetingops_agent.store import MeetingStore


def _analysis(meeting_id="m1"):
    return MeetingAnalysis(
        meeting_id=meeting_id, title="Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya"], summary=["Discussed API"],
        action_items=[ActionItem("Aditya", "Build the API", "Friday", meeting_id, 0.95, "Aditya will build the API by Friday.", "<@111>")],
    )


def test_save_and_reload_analysis_and_transcript(tmp_path):
    db = str(tmp_path / "m.db")
    store = MeetingStore(db)
    analysis = _analysis()
    transcript = Transcript(id="m1", title="Sync", date=None, participants=["Aditya"], text="Aditya will build the API by Friday.")
    store.upsert_meeting("m1", "Sync", "2026-06-29T10:00:00", posted=True)
    store.save_analysis("m1", analysis.to_dict(), analysis.date, "2026-06-29T10:00:00")
    store.save_transcript("m1", transcript.to_dict())
    store.close()

    reopened = MeetingStore(db)
    assert reopened.processed_ids() == {"m1"}
    payloads = reopened.all_analyses()
    assert len(payloads) == 1
    assert MeetingAnalysis.from_dict(payloads[0]) == analysis
    transcripts = reopened.all_transcripts()
    assert Transcript.from_dict(transcripts["m1"]) == transcript


def test_posted_lifecycle(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    store.upsert_meeting("m1", "Sync", "t", posted=False)
    store.save_analysis("m1", _analysis().to_dict(), None, "t")
    assert store.unposted_ids() == {"m1"}
    store.mark_posted("m1")
    assert store.unposted_ids() == set()
    assert store.processed_ids() == {"m1"}


def test_upsert_meeting_is_idempotent(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    store.upsert_meeting("m1", "Sync", "t", posted=False)
    store.upsert_meeting("m1", "Sync renamed", "t2", posted=True)
    assert store.processed_ids() == {"m1"}
    assert store.unposted_ids() == set()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_store.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'meetingops_agent.store'`.

- [ ] **Step 3: Implement `MeetingStore`**

Create `src/meetingops_agent/store.py`:

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_store.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/meetingops_agent/store.py tests/test_store.py
git commit -m "feat(store): add SQLite MeetingStore persistence layer"
```

---

### Task 5: Wire persistence into `RuntimeStore` (hydrate + write-through + posted lifecycle)

**Files:**
- Modify: `src/meetingops_agent/runtime.py`
- Test: `tests/test_runtime_persistence.py` (create)

**Interfaces:**
- Consumes: `MeetingStore` (Task 4), `MeetingAnalysis`/`Transcript` serialization (Task 1).
- Produces: `RuntimeStore` gains:
  - optional attribute `store: MeetingStore | None = None`
  - `hydrate() -> None` — loads processed ids, analyses, transcripts, tasks from `store`.
  - `save_analysis(transcript, analysis, posted=False) -> None` — adds to memory (idempotently) and writes through to `store` without forcing posted.
  - `mark_posted(meeting_id: str) -> None`
  - `unposted_analyses() -> list[MeetingAnalysis]`
  - existing `add(transcript, analysis)` now also writes through and marks posted (backward-compatible default behavior).
- Note: `created_at`/`processed_at` timestamps are produced by the caller (orchestrator) and passed in via `save_analysis`'s use of `analysis`; here we generate them with a module-level helper `_now_iso()` that the orchestrator does not need to supply. (Avoids threading clocks through call sites; SQLite ordering only needs monotonic-ish strings.)

- [ ] **Step 1: Write the failing test**

Create `tests/test_runtime_persistence.py`:

```python
from meetingops_agent.models import ActionItem, MeetingAnalysis, Transcript
from meetingops_agent.runtime import RuntimeStore
from meetingops_agent.store import MeetingStore


def _fixture(meeting_id="m1"):
    transcript = Transcript(id=meeting_id, title="Sync", date=None, participants=["Aditya"], text="Aditya will build the API by Friday.")
    analysis = MeetingAnalysis(
        meeting_id=meeting_id, title="Sync", date=None, participants=["Aditya"],
        summary=["Discussed dealer onboarding and API integration"],
        action_items=[ActionItem("Aditya", "Build the API", "Friday", meeting_id, 0.95, "Aditya will build the API by Friday.", "<@111>")],
    )
    return transcript, analysis


def test_add_writes_through_and_hydrate_restores(tmp_path):
    db = str(tmp_path / "m.db")
    store = MeetingStore(db)
    rt = RuntimeStore(store=store)
    transcript, analysis = _fixture()
    rt.add(transcript, analysis)
    store.close()

    store2 = MeetingStore(db)
    rt2 = RuntimeStore(store=store2)
    rt2.hydrate()
    assert rt2.latest == analysis
    assert rt2.pending_tasks("aditya")[0].task == "Build the API"
    assert rt2.search("integration") == [analysis]
    assert "m1" in rt2.processed_meeting_ids


def test_save_analysis_unposted_then_mark_posted(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    rt = RuntimeStore(store=store)
    transcript, analysis = _fixture()
    rt.save_analysis(transcript, analysis, posted=False)
    assert rt.unposted_analyses() == [analysis]
    rt.mark_posted("m1")
    assert rt.unposted_analyses() == []


def test_runtime_store_works_without_persistence():
    rt = RuntimeStore()  # store is None
    transcript, analysis = _fixture()
    rt.save_analysis(transcript, analysis, posted=False)
    assert rt.latest == analysis
    assert rt.unposted_analyses() == []  # no store => nothing tracked as unposted
    rt.mark_posted("m1")  # no-op, must not raise
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_runtime_persistence.py -v`
Expected: FAIL — `TypeError: RuntimeStore.__init__() got an unexpected keyword argument 'store'`.

- [ ] **Step 3: Implement the persistence wiring**

Replace `src/meetingops_agent/runtime.py` with:

```python
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .models import ActionItem, MeetingAnalysis, Transcript
from .store import MeetingStore

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")


@dataclass
class RuntimeStore:
    store: MeetingStore | None = None
    processed_meeting_ids: set[str] = field(default_factory=set)
    analyses: list[MeetingAnalysis] = field(default_factory=list)
    transcripts: dict[str, Transcript] = field(default_factory=dict)
    tasks: list[ActionItem] = field(default_factory=list)

    def hydrate(self) -> None:
        if not self.store:
            return
        self.processed_meeting_ids = self.store.processed_ids()
        for payload in self.store.all_analyses():
            analysis = MeetingAnalysis.from_dict(payload)
            self.analyses.append(analysis)
            self.tasks.extend(analysis.action_items)
        self.transcripts = {
            mid: Transcript.from_dict(payload)
            for mid, payload in self.store.all_transcripts().items()
        }
        logger.info(
            "Hydrated %d analyses, %d transcripts from store",
            len(self.analyses), len(self.transcripts),
        )

    def _add_memory(self, transcript: Transcript, analysis: MeetingAnalysis) -> None:
        if transcript.id in self.processed_meeting_ids:
            return
        self.processed_meeting_ids.add(transcript.id)
        self.transcripts[transcript.id] = transcript
        self.analyses.append(analysis)
        self.tasks.extend(analysis.action_items)

    def save_analysis(self, transcript: Transcript, analysis: MeetingAnalysis, posted: bool = False) -> None:
        self._add_memory(transcript, analysis)
        if self.store:
            now = _now_iso()
            self.store.save_transcript(transcript.id, transcript.to_dict())
            self.store.save_analysis(transcript.id, analysis.to_dict(), analysis.date, now)
            self.store.upsert_meeting(transcript.id, analysis.title, now, posted=posted)

    def add(self, transcript: Transcript, analysis: MeetingAnalysis) -> None:
        # Backward-compatible: persist and mark posted in one shot.
        self.save_analysis(transcript, analysis, posted=True)

    def mark_posted(self, meeting_id: str) -> None:
        if self.store:
            self.store.mark_posted(meeting_id)

    def unposted_analyses(self) -> list[MeetingAnalysis]:
        if not self.store:
            return []
        unposted = self.store.unposted_ids()
        return [a for a in self.analyses if a.meeting_id in unposted]

    @property
    def latest(self) -> MeetingAnalysis | None:
        return self.analyses[-1] if self.analyses else None

    def pending_tasks(self, owner: str | None = None) -> list[ActionItem]:
        tasks = [task for task in self.tasks if task.status == "pending"]
        if owner:
            needle = owner.strip().lower()
            tasks = [task for task in tasks if task.owner.lower() == needle]
        return tasks

    def search(self, keyword: str) -> list[MeetingAnalysis]:
        needle = keyword.lower().strip()
        if not needle:
            return []
        matches: list[MeetingAnalysis] = []
        for analysis in self.analyses:
            transcript = self.transcripts.get(analysis.meeting_id)
            haystack = "\n".join([
                analysis.title,
                " ".join(analysis.summary),
                " ".join(analysis.decisions),
                " ".join(analysis.blockers),
                transcript.text if transcript else "",
            ]).lower()
            if needle in haystack:
                matches.append(analysis)
        return matches
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_runtime_persistence.py tests/test_formatters_runtime.py -v`
Expected: `test_runtime_persistence.py` PASS. `test_formatters_runtime.py` may FAIL on formatter assertions — those are fixed in Task 6. The `test_runtime_store_tracks...` test that uses `RuntimeStore()` with no store must still construct correctly (it does; `store` defaults to `None`).

- [ ] **Step 5: Commit**

```bash
git add src/meetingops_agent/runtime.py tests/test_runtime_persistence.py
git commit -m "feat(runtime): hydrate from and write through to MeetingStore with posted lifecycle"
```

---

### Task 6: Lean per-person Discord output format (`formatters.py`)

**Files:**
- Modify: `src/meetingops_agent/formatters.py`
- Modify: `tests/test_formatters_runtime.py` (rewrite assertions to new format)
- Test: `tests/test_formatters_grouping.py` (create)

**Interfaces:**
- Consumes: `MeetingAnalysis`, `ActionItem` (with `constraint`).
- Produces:
  - `format_meeting(analysis)` renders only **Meeting, Date, Summary, Tasks** (grouped by owner).
  - `format_action_items(items)` groups trusted items by owner (`discordMention` or `owner`), preserving first-seen order, one `• <task> — <timeline>[; <constraint>]` line per task.
  - `format_summary_and_decisions` and `format_transcript` are unchanged.

- [ ] **Step 1: Write the failing test**

Create `tests/test_formatters_grouping.py`:

```python
from meetingops_agent.formatters import format_action_items, format_meeting
from meetingops_agent.models import ActionItem, MeetingAnalysis


def test_tasks_group_under_one_owner_header_with_constraint_and_timeline():
    items = [
        ActionItem("Aditya", "Build the API.", "Friday", "m1", 0.95, "ev1", "<@111>", constraint="after DB schema is finalized"),
        ActionItem("Aditya", "Write tests.", "Monday", "m1", 0.95, "ev2", "<@111>"),
        ActionItem("Kartik", "Deploy staging.", "Not specified", "m1", 0.95, "ev3", "<@222>"),
    ]
    out = format_action_items(items)
    expected = (
        "👤 <@111>\n"
        "• Build the API — by Friday; after DB schema is finalized\n"
        "• Write tests — by Monday\n"
        "\n"
        "👤 <@222>\n"
        "• Deploy staging — no deadline"
    )
    assert out == expected


def test_no_trusted_items_returns_required_text():
    assert format_action_items([]) == '"No action items were assigned during this meeting."'
    low = [ActionItem("A", "x", "Friday", "m1", 0.5, "ev")]
    assert format_action_items(low) == '"No action items were assigned during this meeting."'


def test_format_meeting_is_lean_no_decisions_blockers_participants():
    analysis = MeetingAnalysis(
        meeting_id="m1", title="Sprint Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya", "Kartik"],
        summary=["Reviewed API progress", "Agreed to ship staging"],
        decisions=["Ship it"], blockers=["CRM creds missing"],
        action_items=[ActionItem("Aditya", "Build the API.", "Friday", "m1", 0.95, "ev1", "<@111>")],
    )
    out = format_meeting(analysis)
    expected = (
        "📋 Meeting: Sprint Sync\n"
        "📅 Date: 29/06/2026\n"
        "\n"
        "📝 Summary\n"
        "• Reviewed API progress\n"
        "• Agreed to ship staging\n"
        "\n"
        "📌 Tasks\n"
        "\n"
        "👤 <@111>\n"
        "• Build the API — by Friday"
    )
    assert out == expected
    assert "Key Decisions" not in out
    assert "Blockers" not in out
    assert "Participants" not in out
    assert "Evidence" not in out
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_formatters_grouping.py -v`
Expected: FAIL — output still in old verbose/decisions format.

- [ ] **Step 3: Rewrite `format_meeting` and `format_action_items`**

In `src/meetingops_agent/formatters.py`, replace the `TASK_SEPARATOR` constant, `format_meeting`, and `format_action_items` with:

```python
def format_meeting(analysis: MeetingAnalysis) -> str:
    summary = _bullet_lines(analysis.summary, "No summary was recorded.")
    return "\n".join(
        [
            f"📋 Meeting: {analysis.title}",
            f"📅 Date: {_format_date_ddmmyyyy(analysis.date)}",
            "",
            "📝 Summary",
            summary,
            "",
            "📌 Tasks",
            "",
            format_action_items(analysis.action_items),
        ]
    )


def format_action_items(items: list[ActionItem]) -> str:
    trusted = [item for item in items if item.confidence >= 0.85 and item.evidence]
    if not trusted:
        return '"No action items were assigned during this meeting."'
    groups: dict[str, list[ActionItem]] = {}
    order: list[str] = []
    for item in trusted:
        key = item.discordMention or item.owner
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    blocks = []
    for key in order:
        lines = [f"👤 {key}"]
        lines.extend(_task_line(item) for item in groups[key])
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _task_line(item: ActionItem) -> str:
    timeline = f"by {item.dueDate}" if item.dueDate and item.dueDate != "Not specified" else "no deadline"
    task = item.task.strip().rstrip(".")
    line = f"• {task} — {timeline}"
    if item.constraint and item.constraint.strip():
        line += f"; {item.constraint.strip()}"
    return line


def _bullet_lines(items: list[str], empty: str) -> str:
    values = [item.strip() for item in items if item and item.strip()]
    if not values:
        values = [empty]
    return "\n".join(f"• {item}" for item in values)
```

Remove the now-unused `TASK_SEPARATOR` constant and the old `_bullet_block` helper **only if** no other function uses them. `format_summary_and_decisions` uses `_bullet_block`; keep `_bullet_block` and leave `format_summary_and_decisions`/`format_transcript` untouched. Remove `TASK_SEPARATOR` (no longer referenced).

- [ ] **Step 4: Rewrite the assertions in `tests/test_formatters_runtime.py`**

Replace `test_format_meeting_matches_required_english_template` body's `expected` and the trailing assertions with the new lean format:

```python
    text = format_meeting(analysis)
    expected = (
        "📋 Meeting: Sales Sync\n"
        "📅 Date: 19/06/2026\n"
        "\n"
        "📝 Summary\n"
        "• Landing page development is complete.\n"
        "• Authentication API integration is pending testing.\n"
        "\n"
        "📌 Tasks\n"
        "\n"
        "👤 <@111>\n"
        "• Send the proposal — by Monday\n"
        "\n"
        "👤 B\n"
        "• Review API logs — no deadline"
    )
    assert text == expected
    assert "**" not in text
    assert "⚠️" not in text
    assert "Confidence:" not in text
    assert "Key Decisions" not in text
```

Replace `test_format_meeting_no_decisions_or_tasks_uses_required_text` with:

```python
def test_format_meeting_no_decisions_or_tasks_uses_required_text():
    analysis = MeetingAnalysis(
        meeting_id="m2",
        title="No Tasks",
        date="2026-06-25 10:20 UTC",
        participants=["Rushikesh"],
        summary=["Status was discussed."],
    )
    text = format_meeting(analysis)
    assert "📅 Date: 25/06/2026" in text
    assert "• Status was discussed." in text
    assert '"No action items were assigned during this meeting."' in text
    assert "Key Decisions" not in text
    assert "👥 Participants" not in text
```

Replace the formatter assertions at the end of `test_runtime_store_tracks_latest_tasks_and_searches_transcripts`:

```python
    formatted = format_action_items(store.pending_tasks())
    assert "👤 Priya" in formatted
    assert "• Contact dealers — no deadline" in formatted
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_formatters_grouping.py tests/test_formatters_runtime.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/meetingops_agent/formatters.py tests/test_formatters_grouping.py tests/test_formatters_runtime.py
git commit -m "feat(formatters): lean summary-first, per-person grouped task format"
```

---

### Task 7: Analyzer — first-name mention matching, constraint parsing, loud fallback, Devanagari/English-output prompt

**Files:**
- Modify: `src/meetingops_agent/analyzer.py`
- Test: `tests/test_analyzer_llm_and_mentions.py` (create)

**Interfaces:**
- Consumes: `ActionItem.constraint` (Task 1).
- Produces:
  - `_mention_for(owner, mapping)` matches a mapping key against the owner's full string **and** its first whitespace token, case-insensitively.
  - `_analysis_from_parsed` reads an optional `constraint` from each LLM action item and passes it to `ActionItem(...)` (validated: only a non-empty string is kept).
  - `analyze()` logs a warning on LLM failure instead of silently passing.
  - `_analyze_with_llm` system prompt + `requiredSchema` updated for Devanagari, English-only output (evidence excepted), and the `constraint` field.

- [ ] **Step 1: Write the failing test**

Create `tests/test_analyzer_llm_and_mentions.py`:

```python
from meetingops_agent.analyzer import _mention_for
from meetingops_agent.models import Transcript
from meetingops_agent.analyzer import TranscriptAnalyzer


def test_mention_matches_first_name_key_for_full_owner_name():
    mapping = {"Aditya": "111", "Kartik": "222"}
    assert _mention_for("Aditya Tile", mapping) == "<@111>"
    assert _mention_for("aditya tile", mapping) == "<@111>"
    assert _mention_for("Kartik", mapping) == "<@222>"
    assert _mention_for("Unknown Person", mapping) is None


def test_analysis_from_parsed_keeps_constraint_and_validates_evidence():
    transcript = Transcript(
        id="m1", title="Sync", date=None, participants=["Aditya"],
        text="Aditya will build the API by Friday after the DB schema is finalized.",
    )
    analyzer = TranscriptAnalyzer(discord_user_mapping={"Aditya": "111"})
    parsed = {
        "meetingSummary": ["Discussed API build"],
        "decisions": [],
        "blockers": [],
        "actionItems": [
            {
                "owner": "Aditya",
                "discordMention": "<@111>",
                "task": "Build the API",
                "dueDate": "Friday",
                "constraint": "after the DB schema is finalized",
                "confidence": 0.95,
                "evidence": "Aditya will build the API by Friday after the DB schema is finalized.",
            }
        ],
    }
    analysis = analyzer._analysis_from_parsed(transcript, parsed)
    assert len(analysis.action_items) == 1
    item = analysis.action_items[0]
    assert item.constraint == "after the DB schema is finalized"
    assert item.dueDate == "Friday"
    assert item.discordMention == "<@111>"


def test_analysis_from_parsed_drops_item_with_unverifiable_evidence():
    transcript = Transcript(id="m1", title="Sync", date=None, participants=["Aditya"], text="Aditya will build the API.")
    analyzer = TranscriptAnalyzer()
    parsed = {"actionItems": [{"owner": "Aditya", "task": "Build the API", "dueDate": None, "confidence": 0.99, "evidence": "TOTALLY DIFFERENT SENTENCE NOT IN TRANSCRIPT"}]}
    analysis = analyzer._analysis_from_parsed(transcript, parsed)
    assert analysis.action_items == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_analyzer_llm_and_mentions.py -v`
Expected: FAIL — `_mention_for("Aditya Tile", ...)` returns `None`; constraint not present on the item.

- [ ] **Step 3a: Fix `_mention_for` to match the first name token**

In `src/meetingops_agent/analyzer.py`, replace `_mention_for` with:

```python
def _mention_for(owner: str, mapping: dict[str, str]) -> str | None:
    if not owner:
        return None
    candidates = [owner.strip().lower()]
    first_token = owner.strip().split()[0].lower() if owner.strip().split() else ""
    if first_token and first_token not in candidates:
        candidates.append(first_token)
    discord_id = None
    for name, value in mapping.items():
        name_lower = name.lower()
        if name_lower in candidates or name_lower.split()[0] in candidates:
            discord_id = value
            break
    if not discord_id:
        return None
    value = str(discord_id).strip()
    if value.startswith("<@") and value.endswith(">"):
        return value
    return f"<@{value}>"
```

- [ ] **Step 3b: Parse `constraint` in `_analysis_from_parsed`**

In `_analysis_from_parsed`, inside the action-item loop, after computing `due_text` and before constructing `ActionItem`, add:

```python
            raw_constraint = item.get("constraint")
            constraint = str(raw_constraint).strip() if raw_constraint else None
            if constraint and constraint.lower() in {"none", "null", "n/a", "not specified", ""}:
                constraint = None
```

Then add `constraint=constraint,` to the `ActionItem(...)` constructor call.

- [ ] **Step 3c: Make the LLM fallback loud**

At the top of `analyzer.py` (after the imports), add:

```python
import logging

logger = logging.getLogger(__name__)
```

Replace the `analyze` method body's `except Exception: pass` block:

```python
    async def analyze(self, transcript: Transcript) -> MeetingAnalysis:
        if self.openai_api_key and self.session:
            try:
                return await self._analyze_with_llm(transcript)
            except Exception as exc:
                logger.warning(
                    "LLM extraction failed for meeting %s; falling back to heuristics: %s",
                    transcript.id, exc,
                )
        return self._analyze_heuristically(transcript)
```

- [ ] **Step 3d: Update the system prompt and `requiredSchema`**

In `_analyze_with_llm`, add `"constraint": "explicit dependency/condition in English or null"` to the action-item object inside `requiredSchema` (after `"evidence"`). Then replace the `system = """ ... """.strip()` string with:

```python
        system = """
You are a production meeting intelligence extractor. Accuracy matters more than completeness — never invent anything.

LANGUAGE IN: The transcript may be English, Hinglish (Roman-script Hindi mixed with English), or Hindi written in Devanagari script (e.g. "अदिति कल तक रिपोर्ट भेजेगी"). Understand all three.

LANGUAGE OUT — STRICT: Write EVERY output value in English, whatever the transcript's language or script. Translate Hindi/Hinglish to natural English for meetingSummary, decisions, blockers, task, and constraint. Transliterate people's names to Latin script (e.g. "अदिति"->"Aditi", "ऋषिकेश"->"Rushikesh"). The ONE exception is `evidence`: copy it EXACTLY from the transcript, verbatim, in its original language and script — do NOT translate or edit the evidence field.

Understand Hindi/Hinglish/Devanagari assignment phrasing, e.g.:
  "Aditya kal tak API integrate karega"  -> owner Aditya, task "Integrate the API", due "Tomorrow"
  "Priya ko dealer data prepare karna hai" -> owner Priya, task "Prepare the dealer data"
  "अदिति कल तक रिपोर्ट भेजेगी"              -> owner Aditi, task "Send the report", due "Tomorrow"
  self-commitments like "main karunga" / "मैं करूँगा" when the speaker is known.

Normalize due dates to English: kal/कल=Tomorrow, aaj/आज=Today, parso/परसों=Day after tomorrow, is hafte=This week, agle hafte=Next week, somvar/सोमवार=Monday, mangalvar/मंगलवार=Tuesday, budhvar/बुधवार=Wednesday, guruvaar/गुरुवार=Thursday, shukravaar/शुक्रवार=Friday, shanivar/शनिवार=Saturday, ravivar/रविवार=Sunday.

NEVER invent tasks, owners, deadlines, constraints, decisions, blockers, or Discord IDs. If something is not explicitly stated, omit it (null).

Return strict JSON only with keys: meetingSummary, decisions, blockers, actionItems.
  meetingSummary: 3-8 concise English bullets; no tasks inside the summary.
  decisions:      only explicit agreements/decisions (exclude maybe/think/could/should).
  blockers:       only explicit blockers/risks/waiting/blocked/dependency statements.
  actionItems:    create one ONLY for an explicit commitment or direct assignment with a named owner:
    owner          assignee's name in Latin script
    discordMention only from discordUserMapping; null if owner not mapped
    task           the action in English, imperative and concise
    dueDate        explicit due date normalized to English, or null
    constraint     explicitly-stated dependency/condition in English (e.g. "after the DB schema is finalized", "if budget is approved"), or null — never guess
    confidence     number; include the item only if >= 0.85
    evidence       the EXACT transcript sentence, verbatim, original language/script (do NOT translate)
Discard ambiguous tasks, no-owner tasks, speculative ideas, questions, brainstorming, complaints, general goals.
""".strip()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_analyzer_llm_and_mentions.py tests/test_analyzer.py -v`
Expected: PASS. (The existing heuristic tests in `test_analyzer.py` still pass because heuristic `ActionItem`s leave `constraint=None` by default and `_mention_for` still resolves the same first-name keys.)

- [ ] **Step 5: Commit**

```bash
git add src/meetingops_agent/analyzer.py tests/test_analyzer_llm_and_mentions.py
git commit -m "feat(analyzer): first-name mentions, constraint parsing, loud fallback, Devanagari+English prompt"
```

---

### Task 8: Fireflies transient-error retry with backoff

**Files:**
- Modify: `src/meetingops_agent/fireflies.py`
- Test: `tests/test_fireflies_retry.py` (create)

**Interfaces:**
- Consumes: `Settings.fireflies_max_retries`, `Settings.fireflies_retry_base_seconds` (passed into `FirefliesClient.__init__`).
- Produces: `FirefliesClient.__init__` gains `max_retries: int = 3`, `retry_base_seconds: float = 2.0`, and an injectable `sleep` coroutine (default `asyncio.sleep`) for testing. `_graphql` retries transient HTTP 5xx (incl. 520) and `aiohttp.ClientError` with exponential backoff; HTTP 429 / GraphQL `too_many_requests` raise `FirefliesRateLimitError` immediately (no retry).

- [ ] **Step 1: Write the failing test**

Create `tests/test_fireflies_retry.py`:

```python
import aiohttp
import pytest

from meetingops_agent.fireflies import FirefliesClient, FirefliesRateLimitError


class FakeResp:
    def __init__(self, status, text="", headers=None, json_body=None):
        self.status = status
        self._text = text
        self.headers = headers or {}
        self._json = json_body if json_body is not None else {"data": {"transcripts": []}}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def text(self):
        return self._text

    async def json(self):
        return self._json


class FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def post(self, *args, **kwargs):
        self.calls += 1
        resp = self._responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


async def _no_sleep(_seconds):
    return None


async def test_retries_520_then_succeeds():
    session = FakeSession([FakeResp(520, "bad gateway"), FakeResp(200, json_body={"data": {"ok": 1}})])
    client = FirefliesClient("key", session, max_retries=3, retry_base_seconds=0.0, sleep=_no_sleep)
    data = await client._graphql("query { ok }")
    assert data == {"ok": 1}
    assert session.calls == 2


async def test_429_raises_immediately_without_retry():
    session = FakeSession([FakeResp(429, "rate limited")])
    client = FirefliesClient("key", session, max_retries=3, retry_base_seconds=0.0, sleep=_no_sleep)
    with pytest.raises(FirefliesRateLimitError):
        await client._graphql("query { ok }")
    assert session.calls == 1


async def test_exhausts_retries_then_raises_runtimeerror():
    session = FakeSession([FakeResp(500), FakeResp(500), FakeResp(500), FakeResp(500)])
    client = FirefliesClient("key", session, max_retries=3, retry_base_seconds=0.0, sleep=_no_sleep)
    with pytest.raises(RuntimeError):
        await client._graphql("query { ok }")
    assert session.calls == 4  # 1 initial + 3 retries
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_fireflies_retry.py -v`
Expected: FAIL — `FirefliesClient.__init__()` does not accept `max_retries`/`retry_base_seconds`/`sleep`.

- [ ] **Step 3: Implement retry/backoff**

In `src/meetingops_agent/fireflies.py`, add imports at the top:

```python
import asyncio
import logging
```

and below the existing imports:

```python
logger = logging.getLogger(__name__)
```

Replace `FirefliesClient.__init__` and `_graphql`:

```python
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
```

Add the private transient marker exception near `FirefliesRateLimitError`:

```python
class _TransientFirefliesError(RuntimeError):
    """Internal marker for retryable Fireflies responses (HTTP 5xx)."""
```

Note: `FirefliesRateLimitError` is **not** caught by the retry `except` clause, so it propagates immediately as required.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_fireflies_retry.py tests/test_fireflies_rate_limit.py -v`
Expected: PASS (both — the existing rate-limit test still sees an immediate raise).

- [ ] **Step 5: Commit**

```bash
git add src/meetingops_agent/fireflies.py tests/test_fireflies_retry.py
git commit -m "feat(fireflies): retry transient 5xx/network errors with backoff; 429 still immediate"
```

---

### Task 9: Orchestrator — post-after-confirmed, rate-limit propagation, retry unposted, logging

**Files:**
- Modify: `src/meetingops_agent/orchestrator.py`
- Modify: `tests/test_orchestrator.py` (update message assertions + add new cases)

**Interfaces:**
- Consumes: `RuntimeStore.save_analysis/mark_posted/unposted_analyses` (Task 5), `FirefliesRateLimitError` (Task 8), `format_meeting` (Task 6).
- Produces: `poll_once()` retries previously-unposted analyses first, persists each analysis before posting, marks posted only after `notify` does not report undelivered, lets `FirefliesRateLimitError` propagate, and logs a per-poll summary. `notify` may return `False` to signal undeliverable (then the meeting stays unposted for retry).

- [ ] **Step 1: Update + add tests**

Replace the body of `tests/test_orchestrator.py` with:

```python
import pytest

from meetingops_agent.analyzer import TranscriptAnalyzer
from meetingops_agent.fireflies import FirefliesRateLimitError
from meetingops_agent.models import Transcript
from meetingops_agent.orchestrator import MeetingOpsOrchestrator
from meetingops_agent.runtime import RuntimeStore
from meetingops_agent.store import MeetingStore


class FakeFireflies:
    def __init__(self, rate_limit_on_get=False):
        self.get_calls = 0
        self.rate_limit_on_get = rate_limit_on_get

    async def list_completed_transcripts(self, limit=5):
        self.last_limit = limit
        return [{"id": "m1", "title": "Ops"}, {"id": "m1", "title": "Ops duplicate"}]

    async def get_transcript(self, transcript_id):
        self.get_calls += 1
        if self.rate_limit_on_get:
            raise FirefliesRateLimitError("rate limited")
        return Transcript(
            id=transcript_id, title="Ops", date=None,
            participants=["Aditya"], text="Aditya will build the API by Friday.",
        )


async def test_poll_once_dedupes_and_posts_once_in_new_format():
    messages = []
    fireflies = FakeFireflies()
    orch = MeetingOpsOrchestrator(
        fireflies=fireflies, analyzer=TranscriptAnalyzer(), store=RuntimeStore(),
        notify=lambda message: messages.append(message),
    )
    assert await orch.poll_once() == 1
    assert await orch.poll_once() == 0
    assert fireflies.get_calls == 1
    assert len(messages) == 1
    assert "👤 Aditya" in messages[0]
    assert "• Build the API — by Friday" in messages[0]
    assert "🚨" not in messages[0]


async def test_rate_limit_from_get_transcript_propagates():
    fireflies = FakeFireflies(rate_limit_on_get=True)
    orch = MeetingOpsOrchestrator(
        fireflies=fireflies, analyzer=TranscriptAnalyzer(), store=RuntimeStore(),
        notify=lambda message: None,
    )
    with pytest.raises(FirefliesRateLimitError):
        await orch.poll_once()


async def test_unposted_meeting_is_retried_next_poll_without_reanalysis(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    rt = RuntimeStore(store=store)
    fireflies = FakeFireflies()
    calls = {"n": 0}

    def flaky_notify(message):
        calls["n"] += 1
        if calls["n"] == 1:
            return False  # undeliverable on first attempt
        return True

    orch = MeetingOpsOrchestrator(
        fireflies=fireflies, analyzer=TranscriptAnalyzer(), store=rt, notify=flaky_notify,
    )
    # First poll: analysis persisted, post reports undelivered -> stays unposted.
    await orch.poll_once()
    assert rt.unposted_analyses() != []
    assert fireflies.get_calls == 1
    # Second poll: retried from store, now delivered, no re-analysis.
    await orch.poll_once()
    assert rt.unposted_analyses() == []
    assert fireflies.get_calls == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_orchestrator.py -v`
Expected: FAIL — current `poll_once` swallows the rate-limit error and has no retry-unposted behavior.

- [ ] **Step 3: Rewrite `poll_once`**

Replace `src/meetingops_agent/orchestrator.py` with:

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_orchestrator.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/meetingops_agent/orchestrator.py tests/test_orchestrator.py
git commit -m "feat(orchestrator): post-after-confirmed, retry unposted, propagate rate limits, log polls"
```

---

### Task 10: Discord bot — startup LLM status, store wiring/hydrate, poll jitter, graceful shutdown, notify returns bool

**Files:**
- Modify: `src/meetingops_agent/discord_bot.py`
- Test: `tests/test_discord_bot_wiring.py` (create)

**Interfaces:**
- Consumes: `MeetingStore` (Task 4), `RuntimeStore.hydrate` (Task 5), retry settings (Task 2), `logging`.
- Produces:
  - `MeetingOpsBot.__init__` constructs `MeetingStore(settings.database_path)` and passes it to `RuntimeStore(store=...)`.
  - `setup_hook` calls `self.store.hydrate()`, constructs `FirefliesClient` with retry settings, logs the LLM `ACTIVE`/`DEGRADED` line, and adds jitter to the poll interval.
  - `notify_default_channel` returns `bool` (`True` delivered, `False` no channel).
  - `close()` closes the SQLite store.
  - module helper `llm_status_line(settings) -> str`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_discord_bot_wiring.py`:

```python
from meetingops_agent.config import Settings
from meetingops_agent.discord_bot import llm_status_line


def _settings(**over):
    base = dict(discord_bot_token="t", fireflies_api_key="k")
    base.update(over)
    return Settings(**base)


def test_llm_status_line_active_when_key_present():
    line = llm_status_line(_settings(openai_api_key="sk-x", openai_model="gpt-4o-mini"))
    assert "ACTIVE" in line
    assert "gpt-4o-mini" in line


def test_llm_status_line_degraded_when_key_missing():
    line = llm_status_line(_settings(openai_api_key=None))
    assert "DEGRADED" in line
    assert "OPENAI_API_KEY" in line
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_discord_bot_wiring.py -v`
Expected: FAIL — `ImportError: cannot import name 'llm_status_line'`.

- [ ] **Step 3: Implement bot changes**

In `src/meetingops_agent/discord_bot.py`:

Add imports near the top:

```python
import logging
import random

from .store import MeetingStore

logger = logging.getLogger(__name__)
```

Add the module-level helper (above the class):

```python
def llm_status_line(settings: Settings) -> str:
    if settings.openai_api_key:
        return f"LLM extraction: ACTIVE (model={settings.openai_model}, base={settings.openai_base_url})"
    return "LLM extraction: DEGRADED — heuristic-only (OPENAI_API_KEY not set)"
```

In `__init__`, replace `self.store = RuntimeStore()` with:

```python
        self.meeting_store = MeetingStore(settings.database_path)
        self.store = RuntimeStore(store=self.meeting_store)
```

In `setup_hook`, after `self.http_session = aiohttp.ClientSession(timeout=timeout)` and before constructing the orchestrator, hydrate and log status, and pass retry settings to `FirefliesClient`:

```python
        self.store.hydrate()
        logger.info(llm_status_line(self.settings))
        fireflies = FirefliesClient(
            self.settings.fireflies_api_key,
            self.http_session,
            self.settings.fireflies_api_url,
            max_retries=self.settings.fireflies_max_retries,
            retry_base_seconds=self.settings.fireflies_retry_base_seconds,
        )
```

(Remove the old `fireflies = FirefliesClient(self.settings.fireflies_api_key, self.http_session, self.settings.fireflies_api_url)` line.)

At the end of `setup_hook`, start the loop **only when polling is enabled** (`>0`), with jitter; otherwise log manual-only mode (replace the final two lines):

```python
        base = self.settings.fireflies_poll_seconds
        if base > 0:
            jitter = random.uniform(0, min(15, base * 0.1))
            self.fireflies_poll.change_interval(seconds=base + jitter)
            self.fireflies_poll.start()
            logger.info("Automatic Fireflies polling enabled every ~%ss", base)
        else:
            logger.info("Automatic polling disabled (FIREFLIES_POLL_SECONDS=0); use /meeting sync")
```

Replace `notify_default_channel` to return a bool:

```python
    async def notify_default_channel(self, message: str) -> bool:
        if not self.notification_channel_id:
            return False
        channel = self.get_channel(self.notification_channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(self.notification_channel_id)
            except Exception:
                channel = None
        if channel and hasattr(channel, "send"):
            await channel.send(truncate_discord(message, self.settings.discord_message_limit))
            return True
        return False
```

Replace `close` to also close the store:

```python
    async def close(self) -> None:
        if self.http_session:
            await self.http_session.close()
        try:
            self.meeting_store.close()
        except Exception:
            logger.exception("Error closing MeetingStore")
        await super().close()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_discord_bot_wiring.py -v`
Expected: PASS.

- [ ] **Step 5: Run the full suite + compile gate**

Run: `uv run --extra dev pytest -q` then `uv run python -m compileall src tests`
Expected: all tests PASS; compile reports no errors.

- [ ] **Step 6: Commit**

```bash
git add src/meetingops_agent/discord_bot.py tests/test_discord_bot_wiring.py
git commit -m "feat(bot): hydrate store, log LLM status, poll jitter, bool notify, close store"
```

---

### Task 11: Entrypoint — initialize logging and graceful shutdown in `main.py`

**Files:**
- Modify: `src/meetingops_agent/main.py`
- Test: `tests/test_main_logging.py` (create)

**Interfaces:**
- Consumes: `configure_logging` (Task 3), `Settings` (Task 2).
- Produces: `main()` configures logging before constructing the bot, defaulting the log file to `<database dir>/meetingops.log` when `LOG_FILE` is unset; logs a redacted startup summary. A helper `resolve_log_file(settings) -> str` is unit-tested.

- [ ] **Step 1: Write the failing test**

Create `tests/test_main_logging.py`:

```python
from meetingops_agent.config import Settings
from meetingops_agent.main import resolve_log_file


def _settings(**over):
    base = dict(discord_bot_token="t", fireflies_api_key="k")
    base.update(over)
    return Settings(**base)


def test_resolve_log_file_defaults_next_to_database():
    s = _settings(database_path="./data/meetingops.db", log_file=None)
    assert resolve_log_file(s).replace("\\", "/") == "data/meetingops.log"


def test_resolve_log_file_uses_explicit_log_file():
    s = _settings(log_file="/var/log/m.log")
    assert resolve_log_file(s) == "/var/log/m.log"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_main_logging.py -v`
Expected: FAIL — `ImportError: cannot import name 'resolve_log_file'`.

- [ ] **Step 3: Implement `main.py`**

Replace `src/meetingops_agent/main.py` with:

```python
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
```

Note: `discord.py`'s `bot.run` already installs SIGINT/SIGTERM handling that triggers `Bot.close()`; our overridden `close()` (Task 10) closes the aiohttp session and the SQLite store, satisfying the graceful-shutdown requirement without manual signal registration (which is not portable to the Windows dev environment).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_main_logging.py -v`
Expected: PASS.

- [ ] **Step 5: Full suite + compile gate**

Run: `uv run --extra dev pytest -q` then `uv run python -m compileall src tests`
Expected: all PASS; no compile errors.

- [ ] **Step 6: Commit**

```bash
git add src/meetingops_agent/main.py tests/test_main_logging.py
git commit -m "feat(main): configure logging and redacted startup summary at entrypoint"
```

---

### Task 12: Manual `/meeting sync` command + manual-only mode (preserve `FIREFLIES_POLL_SECONDS=0`)

**Files:**
- Modify: `src/meetingops_agent/config.py` (preserve a literal `0`)
- Modify: `src/meetingops_agent/discord_bot.py` (add `run_sync` + `/meeting sync` command)
- Test: `tests/test_sync_command.py` (create)
- Modify: `tests/test_config.py` (add a `0`-preservation case)

**Interfaces:**
- Consumes: `MeetingOpsOrchestrator.poll_once` (Task 9), `FirefliesRateLimitError` (Task 8).
- Produces:
  - `config.from_env` preserves `FIREFLIES_POLL_SECONDS=0` (no longer coerced to 300).
  - module function `run_sync(orchestrator) -> str` in `discord_bot.py` that runs one poll and returns a user-facing status string.
  - a `/meeting sync` slash command that calls `run_sync` and replies.

- [ ] **Step 1: Write the failing test**

Create `tests/test_sync_command.py`:

```python
from datetime import datetime, timezone

from meetingops_agent.discord_bot import run_sync
from meetingops_agent.fireflies import FirefliesRateLimitError


class FakeOrch:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    async def poll_once(self):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def test_run_sync_reports_posted_count():
    orch = FakeOrch(2)
    assert await run_sync(orch) == "✅ Synced: 2 new meeting(s) posted."
    assert orch.calls == 1


async def test_run_sync_reports_no_new_meetings():
    assert await run_sync(FakeOrch(0)) == "✅ No new meetings to post."


async def test_run_sync_reports_rate_limit():
    when = datetime(2026, 6, 29, 12, 0, tzinfo=timezone.utc)
    msg = await run_sync(FakeOrch(FirefliesRateLimitError("limited", when)))
    assert "rate limit" in msg.lower()
    assert "2026-06-29" in msg


async def test_run_sync_handles_none_orchestrator():
    assert "starting up" in await run_sync(None)
```

Add to `tests/test_config.py`:

```python
def test_poll_seconds_zero_is_preserved_for_manual_mode(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "t")
    monkeypatch.setenv("FIREFLIES_API_KEY", "k")
    monkeypatch.setenv("FIREFLIES_POLL_SECONDS", "0")
    s = Settings.from_env(env_file=None)
    assert s.fireflies_poll_seconds == 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra dev pytest tests/test_sync_command.py tests/test_config.py -v`
Expected: FAIL — `ImportError: cannot import name 'run_sync'`; and the `0` case fails because `_int_env(...) or 300` coerces `0` to `300`.

- [ ] **Step 3a: Preserve `0` in config**

In `src/meetingops_agent/config.py`, change the poll-seconds line in `from_env`:

```python
            fireflies_poll_seconds=_int_env("FIREFLIES_POLL_SECONDS", 300),
```

(Remove the trailing `or 300`, which turned a literal `0` into `300`. `_int_env` already returns `300` when the variable is unset/empty.)

- [ ] **Step 3b: Add `run_sync` and the `/meeting sync` command**

In `src/meetingops_agent/discord_bot.py`, add the module-level helper (next to `llm_status_line`):

```python
async def run_sync(orchestrator) -> str:
    if orchestrator is None:
        return "⏳ Bot is still starting up; try again in a moment."
    try:
        count = await orchestrator.poll_once()
    except FirefliesRateLimitError as exc:
        retry_text = exc.retry_after.isoformat() if exc.retry_after else "later"
        return f"⏳ Fireflies rate limit reached. Try again after {retry_text}."
    except Exception as exc:
        logger.exception("Manual sync failed")
        return f"🚨 Sync failed: {type(exc).__name__}: {exc}"
    if count == 0:
        return "✅ No new meetings to post."
    return f"✅ Synced: {count} new meeting(s) posted."
```

In `register_commands`, add a `sync` subcommand on the existing `meeting` group (place it before `bot.tree.add_command(meeting)`):

```python
    @meeting.command(name="sync", description="Fetch and post new Fireflies transcripts now")
    async def sync(interaction: discord.Interaction):
        bot.notification_channel_id = interaction.channel_id
        await interaction.response.defer()
        status = await run_sync(bot.orchestrator)
        await send_text(interaction, status)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_sync_command.py tests/test_config.py -v`
Expected: PASS.

- [ ] **Step 5: Full suite + compile gate**

Run: `uv run --extra dev pytest -q` then `uv run python -m compileall src tests`
Expected: all PASS; no compile errors.

- [ ] **Step 6: Commit**

```bash
git add src/meetingops_agent/config.py src/meetingops_agent/discord_bot.py tests/test_sync_command.py tests/test_config.py
git commit -m "feat(bot): add /meeting sync command and manual-only mode (FIREFLIES_POLL_SECONDS=0)"
```

---

## Self-Review

**Spec coverage check (spec → task):**
- §3.A.1 startup ACTIVE/DEGRADED log → Task 10 (`llm_status_line`, logged in `setup_hook`) + Task 11 (logged at startup).
- §3.A.2 no silent fallback → Task 7 (Step 3c).
- §3.A.3 Devanagari + English-everywhere prompt + evidence carve-out → Task 7 (Step 3d).
- §3.A.4 owner→mention first-name matching → Task 7 (Step 3a).
- §3.A.5 new `constraint` field → Task 1 (model) + Task 7 (LLM parse/prompt/schema) + Task 6 (render).
- §3.B persistence (`store.py`, tables, serialization, hydrate, write-through, posted flag) → Task 1 (serialization) + Task 4 (store) + Task 5 (runtime wiring).
- §3.C logging (level, format, stream + rotating file, log points) → Task 3 + log lines across Tasks 5/7/8/9/10/11.
- §3.D.1 mark-posted-after-confirmed → Task 9.
- §3.D.2 rate-limit propagation → Task 9.
- §3.D.3 transient 5xx/520 retry/backoff; 429 immediate → Task 8.
- §3.D.4 no dropped posts when channel unset → Task 9 (`_post` returns False) + Task 10 (`notify_default_channel` returns False).
- §3.D.5 output simplified (lean format) → Task 6.
- §3.D.6 poll jitter + manual-only mode (`=0` disables loop; config preserves `0`) → Task 10 (conditional start) + Task 12 (config `0`-preservation).
- §3.D.7 graceful shutdown (close store) → Task 10 (`close`) + Task 11 (note).
- §3.E lean grouped output format → Task 6.
- §3.F manual `/meeting sync` command (`run_sync` helper) → Task 12.
- §4 config (new env vars + `.env.example`) → Task 2.
- §5 tests → covered per task (round-trip, posted lifecycle, orchestrator retry/propagation, fireflies 520/429, lean format, first-name mention).

**Placeholder scan:** No `TODO`/`TBD`/"handle edge cases"/"similar to Task N" — each step contains concrete code and exact commands. ✓

**Type consistency:** `MeetingStore` method names (`upsert_meeting`, `save_analysis`, `save_transcript`, `mark_posted`, `processed_ids`, `unposted_ids`, `all_analyses`, `all_transcripts`, `close`) are used identically in Task 5. `RuntimeStore` methods (`hydrate`, `save_analysis`, `mark_posted`, `unposted_analyses`) match Task 9 usage. `notify` bool contract (`False` = undelivered) is consistent across Tasks 9 and 10. `_mention_for`, `ActionItem.constraint`, and `to_dict`/`from_dict` signatures are consistent across Tasks 1, 5, 6, 7. ✓

## Notes on testing the LLM path

The LLM HTTP call (`_analyze_with_llm`) is not exercised by an integration test (no network in the suite, no new mock deps). Its **logic** — evidence validation, constraint parsing, mention resolution — is fully tested via `_analysis_from_parsed` in Task 7 with a hand-built `parsed` dict, which is the same code path the live response flows through. The prompt text itself is verified only by `compileall` (syntax) and manual review; correctness of the live extraction is validated operationally per spec §6 (set the key, restart, confirm `LLM extraction: ACTIVE`, watch a Hindi meeting post in English).
