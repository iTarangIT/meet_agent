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
