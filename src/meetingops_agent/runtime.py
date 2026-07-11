from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone

from .dates import anchor_due, parse_base_date
from .models import MeetingAnalysis, Task, Transcript
from .store import MeetingStore

logger = logging.getLogger(__name__)

LAST_DIGEST_KEY = "last_digest_at"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")


def _recency_key(analysis: MeetingAnalysis) -> tuple[date, str]:
    """Sort key for 'most recent meeting'. Undated meetings sort oldest."""
    return (parse_base_date(analysis.date) or date.min, analysis.meeting_id)


def _rows_for_analysis(analysis: MeetingAnalysis) -> list[dict]:
    """Build idempotent task rows for a meeting's action items.

    ordinal is the index in the *full* action_items list (a stable natural key),
    so re-analysis never shifts an existing task's identity. Every item with an
    owner and a task becomes a row: the analyzer already decided what is real.
    """
    base = parse_base_date(analysis.date)
    rows: list[dict] = []
    for index, item in enumerate(analysis.action_items):
        if not (item.owner and item.task):
            continue
        rows.append(
            {
                "source": "meeting",
                "meeting_id": analysis.meeting_id,
                "ordinal": index,
                "owner": item.owner,
                "task": item.task,
                "due_label": item.dueDate,
                "due_date": anchor_due(item.dueDate, base),
                "constraint_text": item.constraint,
                "discord_mention": item.discordMention,
                "status": "pending",
                "created_at": _now_iso(),
                "project": item.project,
            }
        )
    return rows


@dataclass
class RuntimeStore:
    store: MeetingStore | None = None
    processed_meeting_ids: set[str] = field(default_factory=set)
    analyses: list[MeetingAnalysis] = field(default_factory=list)
    transcripts: dict[str, Transcript] = field(default_factory=dict)
    tasks: list[Task] = field(default_factory=list)
    _task_seq: int = 0
    _synced_keys: set[tuple] = field(default_factory=set)

    def hydrate(self) -> None:
        if not self.store:
            return
        self.processed_meeting_ids = self.store.processed_ids()
        for payload in self.store.all_analyses():
            analysis = MeetingAnalysis.from_dict(payload)
            self.analyses.append(analysis)
            # Backfill the tasks table from already-stored meetings (idempotent).
            self.store.sync_meeting_tasks(_rows_for_analysis(analysis))
        self.transcripts = {
            mid: Transcript.from_dict(payload)
            for mid, payload in self.store.all_transcripts().items()
        }
        self._reload_tasks()
        logger.info(
            "Hydrated %d analyses, %d transcripts, %d tasks from store",
            len(self.analyses), len(self.transcripts), len(self.tasks),
        )

    def _reload_tasks(self) -> None:
        if self.store:
            self.tasks = [Task.from_row(row) for row in self.store.all_tasks()]

    def _add_memory(self, transcript: Transcript, analysis: MeetingAnalysis) -> None:
        if transcript.id in self.processed_meeting_ids:
            return
        self.processed_meeting_ids.add(transcript.id)
        self.transcripts[transcript.id] = transcript
        self.analyses.append(analysis)

    def _sync(self, analysis: MeetingAnalysis) -> None:
        rows = _rows_for_analysis(analysis)
        if self.store:
            self.store.sync_meeting_tasks(rows)
            self._reload_tasks()
            return
        for row in rows:  # storeless: mirror INSERT OR IGNORE with synthetic ids
            key = (row["meeting_id"], row["ordinal"])
            if key in self._synced_keys:
                continue
            self._synced_keys.add(key)
            self._task_seq += 1
            self.tasks.append(self._row_to_task(self._task_seq, row))

    @staticmethod
    def _row_to_task(task_id: int, row: dict) -> Task:
        return Task(
            id=task_id,
            source=row["source"],
            meeting_id=row.get("meeting_id"),
            ordinal=row.get("ordinal"),
            owner=row["owner"],
            task=row["task"],
            due_label=row.get("due_label"),
            due_date=row.get("due_date"),
            constraint=row.get("constraint_text"),
            discord_mention=row.get("discord_mention"),
            status=row.get("status", "pending"),
            created_at=row.get("created_at"),
            project=row.get("project"),
        )

    def save_analysis(self, transcript: Transcript, analysis: MeetingAnalysis, posted: bool = False) -> None:
        self._add_memory(transcript, analysis)
        if self.store:
            now = _now_iso()
            self.store.save_transcript(transcript.id, transcript.to_dict())
            self.store.save_analysis(transcript.id, analysis.to_dict(), analysis.date, now)
            self.store.upsert_meeting(transcript.id, analysis.title, now, posted=posted)
        self._sync(analysis)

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

    def recent_analyses(self, limit: int = 5) -> list[MeetingAnalysis]:
        """Meetings newest-first by *meeting date*, not by when we processed them.

        A backfill processes many meetings within seconds, so processing order says
        nothing about recency; the user picks a meeting by when it happened.
        """
        if self.store:
            analyses = [MeetingAnalysis.from_dict(p) for p in self.store.all_analyses()]
        else:
            analyses = list(self.analyses)
        analyses.sort(key=_recency_key, reverse=True)
        return analyses[:limit]

    def get_analysis(self, meeting_id: str) -> MeetingAnalysis | None:
        if self.store:
            payload = self.store.get_analysis(meeting_id)
            return MeetingAnalysis.from_dict(payload) if payload else None
        for analysis in self.analyses:
            if analysis.meeting_id == meeting_id:
                return analysis
        return None

    def open_task_counts(self) -> dict[str, int]:
        if self.store:
            return self.store.open_task_counts()
        counts: dict[str, int] = {}
        for task in self.tasks:
            if task.status == "pending" and task.meeting_id:
                counts[task.meeting_id] = counts.get(task.meeting_id, 0) + 1
        return counts

    # --- digest watermark ----------------------------------------------------

    def meetings_since_digest(self) -> list[MeetingAnalysis]:
        """Meetings processed since the last digest went out, oldest first.

        With no watermark yet (first run after deploy) this is just the most
        recent meeting — so the first digest does not dump the whole backlog.
        """
        if not self.store:
            return [self.latest] if self.latest else []
        watermark = self.store.get_meta(LAST_DIGEST_KEY)
        if not watermark:
            payload = self.store.latest_analysis()
            return [MeetingAnalysis.from_dict(payload)] if payload else []
        return [MeetingAnalysis.from_dict(p) for p in self.store.analyses_since(watermark)]

    def mark_digest_posted(self) -> None:
        if self.store:
            self.store.set_meta(LAST_DIGEST_KEY, _now_iso())

    # --- task queries & lifecycle -------------------------------------------

    def open_tasks(self, owner: str | None = None) -> list[Task]:
        if self.store:
            tasks = [Task.from_row(row) for row in self.store.open_tasks()]
        else:
            tasks = [task for task in self.tasks if task.status == "pending"]
        if owner:
            needle = owner.strip().lower()
            tasks = [task for task in tasks if task.owner.lower() == needle]
        return tasks

    # Backwards-compatible alias.
    def pending_tasks(self, owner: str | None = None) -> list[Task]:
        return self.open_tasks(owner)

    def add_manual_task(
        self,
        owner: str,
        task: str,
        due_label: str | None,
        due_date: str | None,
        discord_mention: str | None,
    ) -> int:
        now = _now_iso()
        if self.store:
            new_id = self.store.add_manual_task(owner, task, due_label, due_date, discord_mention, now)
            self._reload_tasks()
            return new_id
        self._task_seq += 1
        self.tasks.append(
            Task(
                id=self._task_seq,
                source="manual",
                meeting_id=None,
                ordinal=None,
                owner=owner,
                task=task,
                due_label=due_label,
                due_date=due_date,
                constraint=None,
                discord_mention=discord_mention,
                status="pending",
                created_at=now,
            )
        )
        return self._task_seq

    def complete_task(self, task_id: int) -> bool:
        return self._set_status(task_id, "done")

    def _set_status(self, task_id: int, status: str) -> bool:
        if self.store:
            changed = self.store.set_task_status(task_id, status)
            if changed:
                self._reload_tasks()
            return changed
        return self._replace_task(task_id, status=status)

    def remove_task(self, task_id: int) -> bool:
        if self.store:
            changed = self.store.remove_task(task_id)
            if changed:
                self._reload_tasks()
            return changed
        before = len(self.tasks)
        self.tasks = [task for task in self.tasks if task.id != task_id]
        return len(self.tasks) != before

    def set_task_due(self, task_id: int, due_label: str | None, due_date: str | None) -> bool:
        if self.store:
            changed = self.store.update_task_due(task_id, due_label, due_date)
            if changed:
                self._reload_tasks()
            return changed
        return self._replace_task(task_id, due_label=due_label, due_date=due_date)

    def _replace_task(self, task_id: int, **changes) -> bool:
        for index, task in enumerate(self.tasks):
            if task.id == task_id:
                self.tasks[index] = replace(task, **changes)
                return True
        return False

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
