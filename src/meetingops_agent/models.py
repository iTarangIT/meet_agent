from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Minimum confidence for a *heuristically* extracted action item to be trusted.
# The LLM path does not gate on confidence: it is allowed to interpret the
# discussion, so its items carry confidence 1.0 and no verbatim evidence.
CONFIDENCE_THRESHOLD = 0.85


@dataclass(frozen=True)
class LLMProvider:
    """One OpenAI-compatible chat endpoint. The analyzer tries these in order."""

    name: str
    base_url: str
    api_key: str
    model: str
    # OpenAI honours response_format={"type":"json_object"}; not every gateway does,
    # so fallbacks ask for JSON in the prompt and are parsed leniently instead.
    json_mode: bool = True
    # DeepSeek's reasoning mode on NVIDIA NIM must be turned off explicitly, or the
    # model returns its chain of thought instead of the JSON we asked for.
    disable_thinking: bool = False

    def extra_body(self) -> dict[str, Any]:
        if self.disable_thinking:
            return {"chat_template_kwargs": {"thinking": False}}
        return {}


@dataclass(frozen=True)
class Transcript:
    id: str
    title: str
    date: str | None
    participants: list[str]
    text: str
    link: str | None = None
    status: str | None = None
    fireflies_summary: dict[str, Any] = field(default_factory=dict)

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
    # Workstream the task belongs to, e.g. "IoT (Intellicar) Dashboard". Drives
    # the sub-headings under each owner in the Discord post.
    project: str | None = None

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
            "project": self.project,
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
            project=d.get("project"),
        )


@dataclass(frozen=True)
class Task:
    """A tracked task in the unified tasks table (manual or meeting-extracted)."""

    id: int
    source: str  # 'meeting' | 'manual'
    meeting_id: str | None
    ordinal: int | None
    owner: str
    task: str
    due_label: str | None  # human label, e.g. "Friday" / "Not specified"
    due_date: str | None  # absolute ISO date "2026-07-03", or None
    constraint: str | None
    discord_mention: str | None
    status: str = "pending"  # 'pending' | 'done'
    created_at: str | None = None
    project: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "meeting_id": self.meeting_id,
            "ordinal": self.ordinal,
            "owner": self.owner,
            "task": self.task,
            "due_label": self.due_label,
            "due_date": self.due_date,
            "constraint": self.constraint,
            "discord_mention": self.discord_mention,
            "status": self.status,
            "created_at": self.created_at,
            "project": self.project,
        }

    @classmethod
    def from_row(cls, row: Any) -> "Task":
        """Build a Task from a sqlite3.Row (maps constraint_text -> constraint)."""
        keys = row.keys() if hasattr(row, "keys") else []
        return cls(
            id=row["id"],
            source=row["source"],
            meeting_id=row["meeting_id"],
            ordinal=row["ordinal"],
            owner=row["owner"],
            task=row["task"],
            due_label=row["due_label"],
            due_date=row["due_date"],
            constraint=row["constraint_text"],
            discord_mention=row["discord_mention"],
            status=row["status"],
            created_at=row["created_at"],
            project=row["project"] if "project" in keys else None,
        )


@dataclass(frozen=True)
class MeetingAnalysis:
    meeting_id: str
    title: str
    date: str | None
    participants: list[str]
    summary: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    action_items: list[ActionItem] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    transcript_link: str | None = None
    transcript_excerpt: str = ""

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

    def to_structured_json(self) -> dict[str, Any]:
        return {
            "meetingSummary": self.summary,
            "decisions": self.decisions,
            "blockers": self.blockers,
            "actionItems": [
                {
                    "owner": item.owner,
                    "discordMention": item.discordMention,
                    "project": item.project,
                    "task": item.task,
                    "dueDate": None if item.dueDate == "Not specified" else item.dueDate,
                    "confidence": item.confidence,
                    "evidence": item.evidence,
                    "constraint": item.constraint,
                }
                for item in self.action_items
            ],
        }