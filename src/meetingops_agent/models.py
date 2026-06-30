from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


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
                    "task": item.task,
                    "dueDate": None if item.dueDate == "Not specified" else item.dueDate,
                    "confidence": item.confidence,
                    "evidence": item.evidence,
                    "constraint": item.constraint,
                }
                for item in self.action_items
                if item.confidence >= 0.85 and item.evidence
            ],
        }